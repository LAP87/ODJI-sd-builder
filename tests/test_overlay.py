"""Device-free tests for the generic custom-OS overlay core and CLI."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from odji_sd_builder.cli import main
from odji_sd_builder.core.overlay import (
    OverlayError,
    bake_overlay_into_ext4_copy,
    custom_os_plan_fields,
    default_policy,
    overlay_report,
    parse_overlay_manifest,
    policy_from_profile,
    stage_overlay,
    validate_custom_os_profile,
    validate_overlay,
)

REPO = Path(__file__).resolve().parents[1]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_cli(*args: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(args))
    return rc, out.getvalue(), err.getvalue()


def write_overlay(
    root: Path,
    files: list[dict] | None = None,
    dirs: list[dict] | None = None,
    *,
    name: str = "synthetic-overlay",
    version: str = "1.0.0-local",
    kind: str = "script",
    boot: dict | None = None,
    provenance: dict | None = None,
    manifest_name: str = "overlay.json",
    raw_manifest: dict | None = None,
) -> tuple[Path, dict]:
    root.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    for spec in files or []:
        content = spec.get("content", b"payload")
        if isinstance(content, str):
            content = content.encode()
        src = spec.get("src", spec["target"].lstrip("/"))
        src_path = root / src
        src_path.parent.mkdir(parents=True, exist_ok=True)
        src_path.write_bytes(content)
        entry = {
            "src": src,
            "target": spec["target"],
            "mode": spec.get("mode", "0644"),
            "label": spec.get("label", "vendor_file" if spec["target"].startswith("/vendor/") else "system_data_file"),
            "size": len(content),
            "sha256": sha256(content),
        }
        for key in ("uid", "gid"):
            if key in spec:
                entry[key] = spec[key]
        entries.append(entry)
    manifest = {
        "schema_version": 1,
        "name": name,
        "version": version,
        "kind": kind,
        "provenance": provenance if provenance is not None else {
            "source": "local test fixture",
            "license": "MIT",
            "redistributable": True,
        },
        "files": entries,
        "dirs": dirs or [],
    }
    if boot is not None:
        manifest["boot"] = boot
    if raw_manifest is not None:
        manifest = raw_manifest
    manifest_path = root / manifest_name
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path, manifest


def profile_data(kind_list: list[str] | None = None) -> dict:
    custom: dict = {
        "schema_version": 1,
        "supported_kinds": kind_list or ["flat-v1", "script"],
        "vendor": {
            "dir": "/vendor",
            "flat_only": True,
            "label": "u:object_r:vendor_file:s0",
            "allowed_modes": ["0644", "0755"],
            "forbidden_dests": ["/vendor/blocked.so"],
            "preserve_files_sha256": {"lib64/gps.default.so": "a" * 64},
        },
        "data": {
            "dir": "/data",
            "default_label": "u:object_r:system_data_file:s0",
            "shell_tmp_label": "u:object_r:shell_data_file:s0",
            "default_mode": "0771",
        },
        "boot": {
            "handoff_trigger": "custom_os_handoff",
            "service": "custom_os_boot",
            "script": "/data/custom_os/handoff.sh",
            "carrier": "/system/bin/fake_ui",
            "preload": "/vendor/custom_os_preload.so",
            "gates": {"bootmode_path": "/sys/bootmode", "normal": "0"},
        },
    }
    return {"id": "test-profile", "custom_os": custom}


class OverlayValidationTests(unittest.TestCase):
    def test_valid_overlay_report_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(
                root,
                files=[
                    {"target": "/vendor/extra.so", "mode": "0755", "content": b"vendor"},
                    {"target": "/data/app/state/build", "mode": "0644", "content": b"build"},
                    {"target": "/data/local/tmp/app/marker", "label": "shell_data_file",
                     "mode": "0644", "content": b"shell"},
                ],
                dirs=[{"target": "/data/app", "mode": "0771", "label": "system_data_file"}],
                boot={"kind": "script", "script": "/vendor/extra.sh"},
            )
            validated = validate_overlay(manifest_path, root)
            report = overlay_report(validated)
            self.assertEqual(report["name"], "synthetic-overlay")
            self.assertEqual(report["kind"], "script")
            self.assertEqual(report["counts"]["files"], 3)
            self.assertEqual(report["counts"]["dirs"], 1)
            self.assertEqual(len(report["manifest_sha256"]), 64)
            self.assertEqual(len(report["overlay_digest"]), 64)
            by_target = {item["target"]: item for item in report["inputs"]}
            self.assertEqual(by_target["/vendor/extra.so"]["selinux_context"], "u:object_r:vendor_file:s0")
            self.assertEqual(by_target["/vendor/extra.so"]["mode"], "0755")
            self.assertEqual(
                by_target["/data/local/tmp/app/marker"]["selinux_context"],
                "u:object_r:shell_data_file:s0",
            )
            self.assertEqual(report["dirs"][0]["mode"], "0771")
            self.assertEqual(report["boot"]["kind"], "script")
            again = validate_overlay(manifest_path, root)
            self.assertEqual(validated.overlay_digest, again.overlay_digest)
            self.assertEqual(validated.manifest_sha256, again.manifest_sha256)

    def test_manifest_aliases_and_default_src(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            (root / "vendor").mkdir(parents=True)
            (root / "data" / "app").mkdir(parents=True)
            (root / "vendor" / "aliased.so").write_bytes(b"v")
            (root / "data" / "app" / "x").write_bytes(b"d")
            manifest = {
                "schema_version": 1,
                "name": "alias-test",
                "kind": "script",
                "vendor_files": [{
                    "dest": "/vendor/aliased.so", "mode": "0644", "label": "vendor_file",
                    "size": 1, "sha256": sha256(b"v"),
                }],
                "data_dirs": [{"dest": "/data/app", "mode": "0755", "label": "system_data_file"}],
                "data_files": [{
                    "dest": "/data/app/x", "mode": "0644", "label": "system_data_file",
                    "size": 1, "sha256": sha256(b"d"),
                }],
            }
            (root / "overlay.json").write_text(json.dumps(manifest), encoding="utf-8")
            validated = validate_overlay(root)
            self.assertEqual(len(validated.manifest.files), 2)
            self.assertEqual(len(validated.manifest.dirs), 1)

    def test_manifest_and_source_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            base_path, base = write_overlay(root, files=[{"target": "/data/app/file", "content": b"x"}])

            def reject(mutate, *, source_mutate=None):
                data = copy.deepcopy(base)
                mutate(data)
                if source_mutate:
                    source_mutate(root)
                path = root / "overlay.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(OverlayError):
                    validate_overlay(path, root)
                path.write_text(json.dumps(base), encoding="utf-8")

            reject(lambda d: d.update(schema_version=2))
            reject(lambda d: d.update(unexpected_key=True))
            reject(lambda d: d["files"][0].pop("sha256"))
            reject(lambda d: d["files"][0].pop("size"))
            reject(lambda d: d["files"][0].pop("mode"))
            reject(lambda d: d["files"][0].pop("label"))
            reject(lambda d: d["files"][0].update(mode="0999"))
            reject(lambda d: d["files"][0].update(label="vendor_file"))
            reject(lambda d: d["files"][0].update(uid=-1))
            reject(lambda d: d["files"][0].update(src="/etc/passwd"))
            reject(lambda d: d["files"][0].update(src="../escape"))
            reject(lambda d: d["files"][0].update(target="/system/x"))
            reject(lambda d: d["files"][0].update(target="/boot/x"))
            reject(lambda d: d["files"][0].update(target="/cache/x"))
            reject(lambda d: d["files"][0].update(target="/etc/x"))
            reject(lambda d: d["files"][0].update(target="/vendor/sub/x"))
            reject(lambda d: d["files"][0].update(target="/data/a\nb"))
            reject(lambda d: d["files"][0].update(target="/data/local/tmp/x", label="system_data_file"))
            reject(lambda d: d["files"].append(copy.deepcopy(d["files"][0])))
            reject(lambda d: d.update(kind="script", boot={"kind": "other"}))
            # unsupported kind under a profile policy
            base_path.write_text(json.dumps(base), encoding="utf-8")
            with self.assertRaises(OverlayError):
                validate_overlay(base_path, root, policy=policy_from_profile(profile_data(kind_list=["flat-v1"])))
            # missing source, bad hash, bad size and symlink escape
            reject(lambda d: None, source_mutate=lambda r: (r / "data/app/file").unlink())
            (root / "data/app/file").write_bytes(b"x")
            reject(lambda d: d["files"][0].update(sha256="0" * 64))
            reject(lambda d: d["files"][0].update(size=999))
            reject(lambda d: d["files"][0].update(sha256="zz" * 32))
            (root / "data/app/file").write_bytes(b"x")
            reject(lambda d: None, source_mutate=lambda r: (
                (r / "data/app/file").unlink(),
                (r / "data/app/file").symlink_to(r / "secret.txt"),
                (r / "secret.txt").write_bytes(b"x"),
            ))

            # file target vs directory/child conflicts
            data = copy.deepcopy(base)
            data["files"].append({
                "src": "data/app/file/child", "target": "/data/app/file/child",
                "mode": "0644", "label": "system_data_file", "size": 1,
                "sha256": sha256(b"x"),
            })
            (root / "overlay.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(OverlayError):
                validate_overlay(root / "overlay.json", root)

    def test_profile_policy_validation(self) -> None:
        valid = profile_data()
        normalized = validate_custom_os_profile(valid["custom_os"])
        self.assertEqual(normalized["allowed_roots"], ["/vendor", "/data"])
        self.assertEqual(normalized["boot"]["handoff_trigger"], "custom_os_handoff")
        policy = policy_from_profile(valid)
        self.assertEqual(policy.supported_kinds, ("flat-v1", "script"))
        self.assertEqual(policy.boot["service"], "custom_os_boot")

        cases = []
        d = copy.deepcopy(valid["custom_os"]); d["schema_version"] = 2; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["unknown"] = 1; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["allowed_roots"] = ["/system", "/vendor", "/data"]; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["vendor"]["dir"] = "/system/vendor"; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["vendor"]["flat_only"] = True; d["vendor"]["allow_dirs"] = True; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["vendor"]["allowed_modes"] = ["0644", "0999"]; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["vendor"]["label"] = "bad label"; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["vendor"]["preserve_files_sha256"] = {"../x": "a" * 64}; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["vendor"]["preserve_files_sha256"] = {"lib64/x": "zz"}; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["data"]["shell_tmp_prefix"] = "/vendor/tmp"; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["boot"]["script"] = "/system/handoff.sh"; cases.append(d)
        d = copy.deepcopy(valid["custom_os"]); d["boot"]["unknown"] = "x"; cases.append(d)
        for bad in cases:
            with self.assertRaises(OverlayError):
                validate_custom_os_profile(bad)

    def test_profile_policy_applies_to_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            root.mkdir()
            (root / "vendor").mkdir()
            (root / "vendor" / "extra.so").write_bytes(b"v")
            (root / "vendor" / "blocked.so").write_bytes(b"b")
            base = {
                "schema_version": 1, "name": "policy-test", "kind": "script",
                "files": [{
                    "src": "vendor/extra.so", "target": "/vendor/extra.so",
                    "mode": "0644", "label": "vendor_file", "size": 1, "sha256": sha256(b"v"),
                }],
            }
            (root / "overlay.json").write_text(json.dumps(base), encoding="utf-8")
            validated = validate_overlay(root, profile_data=profile_data())
            self.assertEqual(validated.manifest.kind, "script")

            blocked = copy.deepcopy(base)
            blocked["files"][0].update(
                src="vendor/blocked.so", target="/vendor/blocked.so", sha256=sha256(b"b")
            )
            (root / "overlay.json").write_text(json.dumps(blocked), encoding="utf-8")
            with self.assertRaises(OverlayError):
                validate_overlay(root, profile_data=profile_data())

            wrong_kind = copy.deepcopy(base)
            wrong_kind["kind"] = "other-kind"
            (root / "overlay.json").write_text(json.dumps(wrong_kind), encoding="utf-8")
            with self.assertRaises(OverlayError):
                validate_overlay(root, profile_data=profile_data(kind_list=["flat-v1"]))

    def test_plan_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(root, files=[{"target": "/vendor/extra.so"}])
            profile = profile_data()
            validated = validate_overlay(manifest_path, root, profile_data=profile)
            fields = custom_os_plan_fields(profile, validated)
            self.assertTrue(fields["configured"])
            self.assertTrue(fields["enabled"])
            self.assertEqual(fields["boot"]["handoff_trigger"], "custom_os_handoff")
            self.assertEqual(fields["boot"]["preload"], "/vendor/custom_os_preload.so")
            self.assertEqual(fields["overlay"]["name"], "synthetic-overlay")
            self.assertEqual(fields["policy"]["allowed_roots"], ["/vendor", "/data"])
            plain = custom_os_plan_fields({"id": "no-custom-os"})
            self.assertFalse(plain["configured"])
            self.assertFalse(plain["enabled"])
            self.assertIsNone(plain["overlay"])


class OverlayStagingTests(unittest.TestCase):
    def test_stage_tree_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            dest = Path(tmp) / "tree"
            manifest_path, _ = write_overlay(
                root,
                files=[
                    {"target": "/vendor/extra.so", "mode": "0755", "content": b"V"},
                    {"target": "/data/app/cfg", "mode": "0640", "content": b"D"},
                ],
                dirs=[{"target": "/data/app", "mode": "0771", "label": "system_data_file"}],
            )
            validated = validate_overlay(manifest_path, root)
            report = stage_overlay(validated, tree_root=dest)
            self.assertEqual(report["staged_files"], 2)
            self.assertEqual(report["staged_dirs"], 1)
            vendor_file = dest / "vendor" / "extra.so"
            data_file = dest / "data" / "app" / "cfg"
            self.assertEqual(vendor_file.read_bytes(), b"V")
            self.assertEqual(data_file.read_bytes(), b"D")
            self.assertEqual(stat.S_IMODE(vendor_file.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(data_file.stat().st_mode), 0o640)
            self.assertEqual(stat.S_IMODE((dest / "data" / "app").stat().st_mode), 0o771)
            self.assertTrue(all(item["ownership_applied"] is not None for item in report["files"]))
            # Existing regular file target requires overwrite=True.
            with self.assertRaises(OverlayError):
                stage_overlay(validated, tree_root=dest)
            report2 = stage_overlay(validated, tree_root=dest, overwrite=True)
            self.assertEqual(report2["staged_files"], 2)

    def test_stage_rejects_symlink_and_conflict_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(
                root,
                files=[
                    {"target": "/data/evil/file", "content": b"bad"},
                    {"target": "/data/safe/file", "content": b"ok"},
                ],
            )
            validated = validate_overlay(manifest_path, root)
            dest = Path(tmp) / "tree"
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (dest / "data").mkdir(parents=True)
            (dest / "data" / "evil").symlink_to(outside)
            with self.assertRaises(OverlayError):
                stage_overlay(validated, tree_root=dest)
            self.assertFalse((outside / "file").exists())
            self.assertFalse((dest / "data" / "safe" / "file").exists())

            # Existing file conflict fails before writing other files.
            dest2 = Path(tmp) / "tree2"
            (dest2 / "data" / "evil").mkdir(parents=True)
            (dest2 / "data" / "evil" / "file").write_bytes(b"existing")
            with self.assertRaises(OverlayError):
                stage_overlay(validated, tree_root=dest2)
            self.assertFalse((dest2 / "data" / "safe" / "file").exists())

    def test_stage_preserved_file_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(root, files=[{"target": "/vendor/extra.so"}])
            profile = profile_data()
            profile["custom_os"]["vendor"]["preserve_files_sha256"] = {
                "lib64/gps.default.so": sha256(b"stock-gps")
            }
            validated = validate_overlay(manifest_path, root, profile_data=profile)
            dest = Path(tmp) / "vendor"
            (dest / "lib64").mkdir(parents=True)
            gps = dest / "lib64" / "gps.default.so"
            gps.write_bytes(b"stock-gps")
            report = stage_overlay(validated, {"/vendor": dest})
            self.assertEqual(report["preserved"][0]["sha256"], sha256(b"stock-gps"))
            self.assertEqual(gps.read_bytes(), b"stock-gps")
            self.assertEqual((dest / "extra.so").read_bytes(), b"payload")

            gps.write_bytes(b"tampered")
            with self.assertRaises(OverlayError):
                stage_overlay(validated, {"/vendor": dest}, overwrite=True)


@unittest.skipUnless(
    all(shutil.which(tool) for tool in ("debugfs", "e2fsck", "mke2fs")),
    "e2fsprogs host tools not present",
)
class OverlayExt4BakeTests(unittest.TestCase):
    def test_bake_into_ext4_copy_preserves_source_and_stock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            overlay_root = tmp_path / "overlay"
            manifest_path, _ = write_overlay(
                overlay_root,
                files=[
                    {"target": "/vendor/extra.so", "mode": "0755", "label": "vendor_file",
                     "content": b"overlay-vendor"},
                    {"target": "/data/app/file", "mode": "0640", "label": "system_data_file",
                     "content": b"overlay-data"},
                ],
                dirs=[{"target": "/data/app", "mode": "0771", "label": "system_data_file"}],
            )
            profile = profile_data()
            profile["custom_os"]["vendor"]["preserve_files_sha256"] = {
                "lib64/gps.default.so": sha256(b"stock-gps")
            }
            validated = validate_overlay(manifest_path, overlay_root, profile_data=profile)
            source_tree = tmp_path / "source-tree"
            (source_tree / "lib64").mkdir(parents=True)
            (source_tree / "data").mkdir()
            (source_tree / "lib64" / "gps.default.so").write_bytes(b"stock-gps")
            source_img = tmp_path / "source.ext4"
            with source_img.open("wb") as handle:
                handle.truncate(16 * 1024 * 1024)
            subprocess.run(
                ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(source_tree), str(source_img)],
                check=True, capture_output=True,
            )
            source_sha = hashlib.sha256(source_img.read_bytes()).hexdigest()
            dest_img = tmp_path / "dest.ext4"
            report = bake_overlay_into_ext4_copy(
                validated, source_img, dest_img,
                target_prefixes={"/vendor": "/", "/data": "/data"},
            )
            self.assertEqual(hashlib.sha256(source_img.read_bytes()).hexdigest(), source_sha)
            self.assertTrue(dest_img.is_file())
            self.assertEqual(report["checks"]["device_access"], False)
            self.assertTrue(report["checks"]["preserved_files_unchanged"])
            self.assertNotEqual(report["dest_sha256"], source_sha)
            cat_vendor = subprocess.run(
                ["debugfs", "-R", "cat /extra.so", str(dest_img)],
                check=True, capture_output=True,
            ).stdout
            cat_data = subprocess.run(
                ["debugfs", "-R", "cat /data/app/file", str(dest_img)],
                check=True, capture_output=True,
            ).stdout
            cat_stock = subprocess.run(
                ["debugfs", "-R", "cat /lib64/gps.default.so", str(dest_img)],
                check=True, capture_output=True,
            ).stdout
            self.assertEqual(cat_vendor, b"overlay-vendor")
            self.assertEqual(cat_data, b"overlay-data")
            self.assertEqual(cat_stock, b"stock-gps")
            stat_out = subprocess.run(
                ["debugfs", "-R", "stat /extra.so", str(dest_img)],
                check=True, capture_output=True, text=True,
            ).stdout
            self.assertIn("Mode:  0755", stat_out)
            ea_out = subprocess.run(
                ["debugfs", "-R", "ea_get -x /extra.so security.selinux", str(dest_img)],
                check=True, capture_output=True, text=True,
            ).stdout
            self.assertIn((b"u:object_r:vendor_file:s0\0").hex(), ea_out.replace(" ", ""))
            with self.assertRaises(OverlayError):
                bake_overlay_into_ext4_copy(
                    validated, source_img, source_img,
                    target_prefixes={"/vendor": "/", "/data": "/data"},
                )

    def test_data_only_bake_skips_unmapped_vendor_preserved_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            overlay_root = tmp_path / "overlay"
            manifest_path, _ = write_overlay(
                overlay_root,
                files=[
                    {"target": "/data/app/file", "mode": "0640", "label": "system_data_file",
                     "content": b"data-only"},
                ],
                dirs=[{"target": "/data/app", "mode": "0771", "label": "system_data_file"}],
            )
            profile = profile_data()
            profile["custom_os"]["vendor"]["preserve_files_sha256"] = {
                "lib64/gps.default.so": sha256(b"stock-gps")
            }
            validated = validate_overlay(manifest_path, overlay_root, profile_data=profile)
            root_tree = tmp_path / "root-tree"
            (root_tree / "data").mkdir(parents=True)
            source_img = tmp_path / "root.ext4"
            with source_img.open("wb") as handle:
                handle.truncate(16 * 1024 * 1024)
            subprocess.run(
                ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(root_tree), str(source_img)],
                check=True, capture_output=True,
            )
            dest_img = tmp_path / "root-baked.ext4"
            report = bake_overlay_into_ext4_copy(
                validated, source_img, dest_img,
                target_prefixes={"/data": "/data"},
            )
            self.assertEqual(report["baked_roots"], ["/data"])
            self.assertEqual(report["preserved"], [])
            self.assertEqual(report["staged_files"], 1)
            cat_data = subprocess.run(
                ["debugfs", "-R", "cat /data/app/file", str(dest_img)],
                check=True, capture_output=True,
            ).stdout
            self.assertEqual(cat_data, b"data-only")

    def test_cli_bake_overlay_ext4_only_root_split_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            overlay_root = tmp_path / "overlay"
            manifest_path, _ = write_overlay(
                overlay_root,
                files=[
                    {"target": "/vendor/extra.so", "mode": "0755", "label": "vendor_file",
                     "content": b"vendor-bin"},
                    {"target": "/data/app/file", "mode": "0640", "label": "system_data_file",
                     "content": b"data-bin"},
                ],
                dirs=[{"target": "/data/app", "mode": "0771", "label": "system_data_file"}],
            )
            vendor_tree = tmp_path / "vendor-tree"
            vendor_tree.mkdir()
            vendor_img = tmp_path / "vendor.ext4"
            with vendor_img.open("wb") as handle:
                handle.truncate(16 * 1024 * 1024)
            subprocess.run(
                ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(vendor_tree), str(vendor_img)],
                check=True, capture_output=True,
            )
            root_tree = tmp_path / "root-tree"
            (root_tree / ".n3-android-29024" / "data").mkdir(parents=True)
            root_img = tmp_path / "root.ext4"
            with root_img.open("wb") as handle:
                handle.truncate(16 * 1024 * 1024)
            subprocess.run(
                ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(root_tree), str(root_img)],
                check=True, capture_output=True,
            )

            # Without --only-root, mapping only /vendor fails closed on a combined overlay.
            rc, _, err = run_cli(
                "bake-overlay-ext4",
                "--manifest", str(manifest_path),
                "--overlay-root", str(overlay_root),
                "--source-image", str(vendor_img),
                "--dest-image", str(tmp_path / "fail-missing-root.ext4"),
                "--map", "/vendor=/",
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("missing target prefix", err)

            # Unknown or unmapped --only-root fails closed.
            for bad_args in (
                ("--only-root", "/unknown", "--map", "/vendor=/"),
                ("--only-root", "/data", "--map", "/vendor=/"),
            ):
                rc, _, _ = run_cli(
                    "bake-overlay-ext4",
                    "--manifest", str(manifest_path),
                    "--overlay-root", str(overlay_root),
                    "--source-image", str(vendor_img),
                    "--dest-image", str(tmp_path / "fail-bad-only-root.ext4"),
                    *bad_args,
                )
                self.assertNotEqual(rc, 0)

            # Split baking via CLI succeeds for /vendor and /data independently.
            rc, out, err = run_cli(
                "bake-overlay-ext4",
                "--manifest", str(manifest_path),
                "--overlay-root", str(overlay_root),
                "--source-image", str(vendor_img),
                "--dest-image", str(tmp_path / "vendor-baked.ext4"),
                "--only-root", "/vendor",
                "--map", "/vendor=/",
                "--json",
            )
            self.assertEqual(rc, 0, err)
            vrep = json.loads(out)
            self.assertEqual(vrep["baked_roots"], ["/vendor"])
            self.assertEqual(vrep["staged_files"], 1)

            rc, out, err = run_cli(
                "bake-overlay-ext4",
                "--manifest", str(manifest_path),
                "--overlay-root", str(overlay_root),
                "--source-image", str(root_img),
                "--dest-image", str(tmp_path / "root-baked.ext4"),
                "--only-root", "/data",
                "--map", "/data=/.n3-android-29024/data",
                "--json",
            )
            self.assertEqual(rc, 0, err)
            rrep = json.loads(out)
            self.assertEqual(rrep["baked_roots"], ["/data"])
            self.assertEqual(rrep["staged_files"], 1)
            self.assertEqual(rrep["staged_dirs"], 1)
            cat_data = subprocess.run(
                ["debugfs", "-R", "cat /.n3-android-29024/data/app/file", str(tmp_path / "root-baked.ext4")],
                check=True, capture_output=True,
            ).stdout
            self.assertEqual(cat_data, b"data-bin")


class OverlayCliTests(unittest.TestCase):
    def test_cli_validate_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(root, files=[{"target": "/vendor/extra.so"}])
            rc, out, err = run_cli(
                "validate-overlay", "--manifest", str(manifest_path),
                "--overlay-root", str(root), "--json",
            )
            self.assertEqual(rc, 0, err)
            report = json.loads(out)
            self.assertEqual(report["counts"]["files"], 1)
            self.assertEqual(report["inputs"][0]["target"], "/vendor/extra.so")
            (root / "vendor" / "extra.so").write_bytes(b"tampered")
            rc, _, err = run_cli(
                "validate-overlay", "--manifest", str(manifest_path),
                "--overlay-root", str(root),
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("error:", err)

    def test_cli_validate_overlay_with_profile_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "overlay"
            manifest_path, _ = write_overlay(root, files=[{"target": "/vendor/extra.so"}])
            profiles = tmp_path / "profiles"
            profiles.mkdir()
            data = json.loads((REPO / "profiles" / "n3-29024.json").read_text(encoding="utf-8"))
            data["id"] = "overlay-test-profile"
            data["custom_os"] = profile_data()["custom_os"]
            (profiles / "overlay-test.json").write_text(json.dumps(data), encoding="utf-8")
            rc, out, err = run_cli(
                "validate-overlay", "--manifest", str(manifest_path),
                "--overlay-root", str(root), "--profile", "overlay-test-profile",
                "--profiles-dir", str(profiles), "--json",
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["kind"], "script")

    def test_cli_stage_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(root, files=[{"target": "/vendor/extra.so"}])
            dest = Path(tmp) / "dest"
            rc, out, err = run_cli(
                "stage-overlay", "--manifest", str(manifest_path),
                "--overlay-root", str(root), "--dest-root", str(dest), "--json",
            )
            self.assertEqual(rc, 0, err)
            report = json.loads(out)
            self.assertEqual(report["stage"]["staged_files"], 1)
            self.assertEqual((dest / "vendor" / "extra.so").read_bytes(), b"payload")


class OverlayCleanRoomTests(unittest.TestCase):
    def test_core_and_docs_have_no_host_paths_or_vendor_code(self) -> None:
        core = (REPO / "odji_sd_builder" / "core" / "overlay.py").read_text(encoding="utf-8")
        self.assertNotIn("/tmp/opencode", core)
        self.assertNotIn("/home/", core)
        self.assertNotIn("tinkerglass", core.lower())
        self.assertNotIn("raven", core.lower())
        docs = REPO / "docs" / "OVERLAY.md"
        self.assertTrue(docs.is_file())
        text = docs.read_text(encoding="utf-8")
        self.assertNotIn("/tmp/opencode", text)
        self.assertNotIn("/home/", text)


if __name__ == "__main__":
    unittest.main()
