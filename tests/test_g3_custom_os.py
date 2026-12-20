"""Device-free tests for G3 38460 custom-OS policy, hook resolution and overlay flow."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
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
from odji_sd_builder.profile import ProfileError, load_profile, validate_profile
from odji_sd_builder.plugins.g3.constants import STOCK_GPS_HAL_SHA256, profile_from_core
from odji_sd_builder.plugins.g3.custom_os import (
    G3_CUSTOM_OS_HOOK_DEFAULTS,
    custom_os_hook_manifest_fields,
    resolve_custom_os_hook,
    resolve_custom_os_options,
)
from odji_sd_builder.plugins.g3.initramfs import (
    _read_sections,
    compile_custom_os_preload,
    generate_sd_init_rc,
)

REPO = Path(__file__).resolve().parents[1]
PROFILES = REPO / "profiles"
G3_DIR = REPO / "odji_sd_builder" / "plugins" / "g3"
LIVE_STOCK = Path.home() / ".opendji-safe" / "g3-1600-live" / "extracted"
ZIG = Path("/tmp/opencode/toolchains/zig-x86_64-linux-0.15.2/zig")
ALPINE = Path("/tmp/opencode/n3-bundle/cache/alpine-initramfs-virt-aarch64")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_cli(*args: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(args))
    return rc, out.getvalue(), err.getvalue()


def write_overlay(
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
            "sha256": sha256(content),
        })
    manifest = {
        "schema_version": 1,
        "name": "synthetic-g3-overlay",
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


class G3ProfileCustomOsTests(unittest.TestCase):
    def test_g3_profiles_declare_valid_custom_os_policy(self) -> None:
        for build in ("35808", "38460"):
            raw = json.loads((PROFILES / f"g3-{build}.json").read_text(encoding="utf-8"))
            self.assertIn("custom_os", raw)
            normalized = validate_custom_os_profile(raw["custom_os"])
            self.assertIsNotNone(normalized)
            self.assertEqual(normalized["allowed_roots"], ["/vendor", "/data"])
            self.assertEqual(normalized["supported_kinds"], ["flat-v1", "script"])
            self.assertTrue(normalized["vendor"]["flat_only"])
            self.assertFalse(normalized["vendor"]["allow_dirs"])
            self.assertTrue(normalized["data"]["allow_dirs"])
            self.assertEqual(normalized["data"]["shell_tmp_prefix"], "/data/local/tmp")
            self.assertEqual(normalized["boot"]["service"], "g3_custom_os")
            self.assertEqual(normalized["boot"]["carrier"], "/system/bin/dji_glasses")
            self.assertEqual(normalized["boot"]["preload"], "/vendor/g3_custom_os.so")
            self.assertEqual(normalized["boot"]["script"], "/data/g3/custom_os_handoff.sh")
            self.assertEqual(normalized["boot"]["handoff_trigger"], "sd_os_handoff")
            preserved = normalized["vendor"]["preserve_files_sha256"]
            self.assertEqual(
                preserved["build.prop"],
                raw["stock_hashes"]["stock_vendor_build_prop_sha256"],
            )
            self.assertEqual(preserved["lib64/gps.default.so"], STOCK_GPS_HAL_SHA256)
            profile = load_profile(PROFILES / f"g3-{build}.json")
            policy = policy_from_profile(profile.data)
            self.assertEqual(policy.boot["service"], "g3_custom_os")
            self.assertEqual(policy.supported_kinds, ("flat-v1", "script"))
            self.assertEqual(profile_from_core(profile).custom_os, raw["custom_os"])

    def test_malformed_custom_os_profile_fails_closed(self) -> None:
        raw = json.loads((PROFILES / "g3-38460.json").read_text(encoding="utf-8"))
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


class G3CustomOsHookResolutionTests(unittest.TestCase):
    def test_hook_resolution_defaults_and_fail_closed(self) -> None:
        self.assertIsNone(resolve_custom_os_hook(None))
        self.assertIsNone(resolve_custom_os_hook(False))
        self.assertIsNone(resolve_custom_os_hook("0"))
        self.assertIsNone(resolve_custom_os_hook("none"))
        defaults = resolve_custom_os_hook(True)
        self.assertEqual(defaults, G3_CUSTOM_OS_HOOK_DEFAULTS)
        self.assertEqual(defaults["service"], "g3_custom_os")
        self.assertEqual(defaults["preload"], "/vendor/g3_custom_os.so")
        self.assertEqual(defaults["script"], "/data/g3/custom_os_handoff.sh")
        self.assertEqual(defaults["trigger"], "sd_os_handoff")
        self.assertEqual(
            resolve_custom_os_hook({"schema_version": 1, "boot": {}})["service"],
            "g3_custom_os",
        )
        custom = resolve_custom_os_hook(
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
        self.assertEqual(custom["gates"], {"bootmode_normal": "0"})
        self.assertEqual(
            resolve_custom_os_hook(
                {"service": "my_hook", "preload": "/vendor/my_hook.so"}
            )["service"],
            "my_hook",
        )
        for bad in (
            {"carrier": "/system/bin/sh"},
            {"preload": "/system/evil.so"},
            {"preload": "/vendor/evil.txt"},
            {"trigger": "1bad"},
            {"script": "/system/handoff.sh"},
            {"script": "/data/g3/../escape.sh"},
            {"script": "/data/g3/tinkerglass.sh"},
            {"service": "raven_boot"},
            {"service": "Bad Name"},
            {"unknown": "x"},
            {"trigger": "a_b", "handoff_trigger": "c_d"},
            {"boot": {"schema_version": 2}},
            "maybe",
            42,
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_custom_os_hook(bad)
        with self.assertRaises(ValueError):
            generate_sd_init_rc(
                Path("/nonexistent"), profile_from_core(load_profile(PROFILES / "g3-38460.json")),
                custom_os_hook={"carrier": "/system/bin/sh"},
            )

    def test_build_option_resolution_is_opt_in_and_profile_aware(self) -> None:
        profile = load_profile(PROFILES / "g3-38460.json")
        self.assertIsNone(resolve_custom_os_options({}, profile.data))
        auto = resolve_custom_os_options({}, profile.data, auto_enable_from_profile=True)
        self.assertEqual(auto["service"], "g3_custom_os")
        self.assertEqual(
            resolve_custom_os_options({"custom_os_hook": "1"}, profile.data)["service"],
            "g3_custom_os",
        )
        self.assertIsNone(resolve_custom_os_options({"custom_os_hook": "0"}, profile.data))
        self.assertIsNone(resolve_custom_os_options({"custom_os_hook": False}, profile.data))
        self.assertEqual(
            resolve_custom_os_options({"custom_os": "/local/overlay"}, profile.data)["script"],
            "/data/g3/custom_os_handoff.sh",
        )
        self.assertEqual(
            resolve_custom_os_options({"overlay": "/local/overlay"}, profile.data)["service"],
            "g3_custom_os",
        )
        self.assertEqual(
            resolve_custom_os_options({"custom_os": True}, profile.data)["service"],
            "g3_custom_os",
        )
        self.assertIsNone(resolve_custom_os_options({"custom_os": "none"}, profile.data))
        self.assertIsNone(resolve_custom_os_options({"custom_os": "0"}, profile.data))
        self.assertEqual(
            resolve_custom_os_options(
                {"custom_os_hook": "1"},
                {"custom_os": {"schema_version": 1, "boot": {"service": "custom_os_boot"}}},
            )["service"],
            "custom_os_boot",
        )
        self.assertEqual(
            resolve_custom_os_options(
                {"custom_os": {"service": "direct_hook", "preload": "/vendor/direct.so"}},
                profile.data,
            )["service"],
            "direct_hook",
        )
        self.assertEqual(
            resolve_custom_os_options({"overlay": "", "custom_os": ""}, profile.data),
            None,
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
                resolve_custom_os_options(bad, profile.data)
        with self.assertRaises(ValueError):
            resolve_custom_os_options({"custom_os_hook": "1"}, {"custom_os": "bad"})
        with self.assertRaises(ValueError):
            resolve_custom_os_options({"custom_os_hook": "1"}, {"custom_os": {"boot": {"carrier": "/system/bin/sh"}}})

    def test_manifest_fields_validate_preload_and_sha(self) -> None:
        hook = resolve_custom_os_hook(True)
        fields = custom_os_hook_manifest_fields(
            hook, preload_output="g3_custom_os.so", preload_sha256="a" * 64
        )
        self.assertEqual(fields["service"], "g3_custom_os")
        self.assertEqual(fields["preload_output"], "g3_custom_os.so")
        self.assertEqual(fields["preload_mode"], "0644")
        self.assertEqual(fields["marker_env"], "G3_CUSTOM_OS=1")
        self.assertEqual(fields["script_env"], "G3_CUSTOM_OS_SCRIPT=/data/g3/custom_os_handoff.sh")
        self.assertIn("dji.glasses_service=1", fields["stock_ui_fallback"])
        with self.assertRaises(ValueError):
            custom_os_hook_manifest_fields(hook, preload_output="other.so", preload_sha256="a" * 64)
        with self.assertRaises(ValueError):
            custom_os_hook_manifest_fields(hook, preload_output="g3_custom_os.so", preload_sha256="zz")

    def test_preload_template_is_clean_room(self) -> None:
        template = (G3_DIR / "c" / "custom_os.c").read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: MIT", template)
        self.assertIn("G3_CUSTOM_OS", template)
        self.assertIn("LD_PRELOAD=", template)
        self.assertIn("/proc/self/environ", template)
        self.assertIn("/data/", template)
        self.assertIn("/vendor/", template)
        for name in ("tinkerglass", "raven"):
            self.assertNotIn(name, template.lower())


class G3OverlayPolicyTests(unittest.TestCase):
    def test_real_profile_policy_accepts_g3_flat_vendor_and_data_tree(self) -> None:
        profile = load_profile(PROFILES / "g3-38460.json")
        manifest = {
            "schema_version": 1,
            "name": "g3-policy-test",
            "kind": "script",
            "dirs": [
                {"target": "/data/g3", "mode": "0771", "label": "system_data_file"},
                {"target": "/data/local/tmp/tg", "mode": "0700", "label": "shell_data_file"},
            ],
            "files": [
                {
                    "src": "vendor/g3_custom_os.so", "target": "/vendor/g3_custom_os.so",
                    "mode": "0644", "label": "vendor_file", "size": 3,
                    "sha256": sha256(b"so!"),
                },
                {
                    "src": "data/g3/custom_os_handoff.sh",
                    "target": "/data/g3/custom_os_handoff.sh", "mode": "0755",
                    "label": "system_data_file", "size": 2, "sha256": sha256(b"sh"),
                },
                {
                    "src": "data/local/tmp/tg/marker", "target": "/data/local/tmp/tg/marker",
                    "mode": "0600", "label": "shell_data_file", "size": 1,
                    "sha256": sha256(b"x"),
                },
            ],
        }
        parsed = parse_overlay_manifest(manifest, policy_from_profile(profile.data))
        self.assertEqual(parsed.kind, "script")
        self.assertEqual(len(parsed.files), 3)
        self.assertEqual(len(parsed.dirs), 2)

        for mutate in (
            lambda d: d["files"][0].update(target="/vendor/sub/nested.so"),
            lambda d: d["files"][0].update(target="/vendor/build.prop"),
            lambda d: d["files"][0].update(target="/vendor/default.prop"),
            lambda d: d["files"][0].update(target="/system/bin/x"),
            lambda d: d["files"][0].update(label="system_data_file"),
            lambda d: d.update(kind="other-kind"),
            lambda d: d.update(kind="flat-v1", boot={"kind": "script"}),
            lambda d: d["files"][2].update(label="system_data_file"),
            lambda d: d["dirs"][0].update(mode="0999"),
        ):
            bad = copy.deepcopy(manifest)
            mutate(bad)
            with self.assertRaises(OverlayError):
                parse_overlay_manifest(bad, policy_from_profile(profile.data))

    def test_cli_validate_overlay_with_g3_profile_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "overlay"
            manifest_path, _ = write_overlay(
                root,
                files=[
                    {"target": "/vendor/g3_custom_os.so", "content": b"preload"},
                    {"target": "/data/g3/custom_os_handoff.sh", "mode": "0755", "content": "# script\n"},
                ],
                dirs=[{"target": "/data/g3", "mode": "0771", "label": "system_data_file"}],
            )
            rc, out, err = run_cli(
                "validate-overlay", "--profile", "g3-38460",
                "--manifest", str(manifest_path), "--overlay-root", str(root), "--json",
            )
            self.assertEqual(rc, 0, err)
            report = json.loads(out)
            self.assertEqual(report["counts"]["files"], 2)
            self.assertEqual(report["kind"], "script")

    def test_g3_stage_and_bake_use_subtree_layout_and_preserve_stock(self) -> None:
        raw = json.loads((PROFILES / "g3-38460.json").read_text(encoding="utf-8"))
        raw["custom_os"]["vendor"]["preserve_files_sha256"] = {
            "build.prop": sha256(b"stock-build-prop"),
            "lib64/gps.default.so": sha256(b"stock-gps"),
        }
        profile = {"id": raw["id"], "custom_os": raw["custom_os"]}
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "overlay"
            manifest_path, _ = write_overlay(
                root,
                files=[
                    {"target": "/vendor/g3_custom_os.so", "mode": "0644", "content": b"pre"},
                    {"target": "/data/g3/custom_os_handoff.sh", "mode": "0755", "content": b"#!/system/bin/sh\n"},
                ],
                dirs=[{"target": "/data/g3", "mode": "0771", "label": "system_data_file"}],
            )
            validated = validate_overlay(manifest_path, root, profile_data=profile)
            vendor = tmp_path / "vendor"
            data = tmp_path / "data"
            (vendor / "lib64").mkdir(parents=True)
            (data).mkdir()
            (vendor / "build.prop").write_bytes(b"stock-build-prop")
            (vendor / "lib64" / "gps.default.so").write_bytes(b"stock-gps")
            report = stage_overlay(validated, {"/vendor": vendor, "/data": data})
            self.assertEqual(report["staged_files"], 2)
            self.assertEqual(report["staged_dirs"], 1)
            self.assertEqual((vendor / "g3_custom_os.so").read_bytes(), b"pre")
            self.assertEqual((data / "g3" / "custom_os_handoff.sh").read_bytes(), b"#!/system/bin/sh\n")
            self.assertEqual(len(report["preserved"]), 2)
            (vendor / "build.prop").write_bytes(b"tampered")
            with self.assertRaises(OverlayError):
                stage_overlay(validated, {"/vendor": vendor, "/data": data}, overwrite=True)
            # Restore stock hash; test debugfs baking into a G3-layout ext4 copy when tools exist.
            (vendor / "build.prop").write_bytes(b"stock-build-prop")
            if all(shutil.which(t) for t in ("debugfs", "e2fsck", "mke2fs")):
                source_tree = tmp_path / "image-tree"
                (source_tree / "lib64").mkdir(parents=True)
                (source_tree / ".g3-android-38460" / "data").mkdir(parents=True)
                (source_tree / "build.prop").write_bytes(b"stock-build-prop")
                (source_tree / "lib64" / "gps.default.so").write_bytes(b"stock-gps")
                source_img = tmp_path / "source.ext4"
                with source_img.open("wb") as handle:
                    handle.truncate(16 * 1024 * 1024)
                subprocess.run(
                    ["mke2fs", "-q", "-F", "-t", "ext4", "-d", str(source_tree), str(source_img)],
                    check=True, capture_output=True,
                )
                dest_img = tmp_path / "dest.ext4"
                baked = bake_overlay_into_ext4_copy(
                    validated, source_img, dest_img,
                    target_prefixes={"/vendor": "/", "/data": "/.g3-android-38460/data"},
                )
                self.assertTrue(baked["checks"]["debugfs_readback_ok"])
                self.assertTrue(baked["checks"]["preserved_files_unchanged"])
                vendor_bytes = subprocess.run(
                    ["debugfs", "-R", "cat /g3_custom_os.so", str(dest_img)],
                    check=True, capture_output=True,
                ).stdout
                data_bytes = subprocess.run(
                    ["debugfs", "-R", "cat /.g3-android-38460/data/g3/custom_os_handoff.sh", str(dest_img)],
                    check=True, capture_output=True,
                ).stdout
                self.assertEqual(vendor_bytes, b"pre")
                self.assertEqual(data_bytes, b"#!/system/bin/sh\n")
                stat_out = subprocess.run(
                    ["debugfs", "-R", "ea_get -x /g3_custom_os.so security.selinux", str(dest_img)],
                    check=True, capture_output=True, text=True,
                ).stdout
                self.assertIn((b"u:object_r:vendor_file:s0\0").hex(), stat_out.replace(" ", ""))


SDSVC_REQUIRED = (
    "stock_root/stock_init.rc",
    "stock_root/stock_init.devtmpfs.rc",
    "stock_root/stock_init.environ.rc",
    "stock_configs/product_config.sh",
    "system_init/dji_glasses.rc",
    "system_init/logd.rc",
    "system_init/servicemanager.rc",
    "system_init/vold.rc",
    "system_init/init.e3t.rc",
)
INITRAMFS_REQUIRED = SDSVC_REQUIRED + (
    "stock_configs/dji.json",
    "stock_configs/fstab.e3t",
    "stock_configs/media_storage_conf.json",
    "modules.sha256",
    "logo",
    "iris_firmware/iris6.fw",
)


@unittest.skipUnless(
    all((LIVE_STOCK / name).is_file() for name in SDSVC_REQUIRED),
    "live G3 38460 extracted stock artifacts not present",
)
class G3LiveSdsvcTests(unittest.TestCase):
    def test_38460_default_and_hook_sdsvc(self) -> None:
        profile = load_profile(PROFILES / "g3-38460.json")
        bp = profile_from_core(profile)
        default = generate_sd_init_rc(LIVE_STOCK, bp)
        sections = _read_sections(default)
        self.assertEqual(
            sections["on sd_os_handoff"],
            ["setprop sys.g3_sd_os.handoff_ready 1"],
        )
        self.assertFalse(any(h.startswith("service g3_custom_os ") for h in sections))
        self.assertNotIn("ld_preload", default.decode("utf-8").lower())
        self.assertIn("service sd_tinkerglass_boot /system/bin/sh /cache/sd_tinkerglass_boot.sh", sections)
        boot = sections["on boot"]
        self.assertLess(boot.index("start sd_tinkerglass_boot"), boot.index("trigger sd_os_handoff"))
        self.assertIn("setprop dji.interconnect_service 1", boot)
        self.assertIn("service interconnect_service /system/bin/interconnect_service", sections)

        hooked = generate_sd_init_rc(LIVE_STOCK, bp, custom_os_hook=True)
        hs = _read_sections(hooked)
        header = "service g3_custom_os /system/bin/dji_glasses"
        self.assertIn(header, hs)
        self.assertEqual(
            hs[header],
            [
                "user root",
                "group root system input",
                "disabled",
                "oneshot",
                "setenv PATH /system/bin:/system/xbin:/vendor/bin",
                "setenv LD_PRELOAD /vendor/g3_custom_os.so",
                "setenv G3_CUSTOM_OS 1",
                "setenv G3_CUSTOM_OS_SCRIPT /data/g3/custom_os_handoff.sh",
            ],
        )
        self.assertEqual(
            hs["on sd_os_handoff"],
            ["setprop sys.g3_sd_os.handoff_ready 1", "start g3_custom_os"],
        )
        self.assertEqual(hs["on property:dji.glasses_service=1"], ["start dji_glasses"])
        self.assertIn("service dji_glasses /system/bin/dji_glasses -g -f", hs)
        hboot = hs["on boot"]
        self.assertIn("setprop dji.glasses_service 1", hboot)
        self.assertLess(hboot.index("setprop dji.glasses_service 1"), hboot.index("trigger sd_os_handoff"))
        self.assertNotIn("start sd_tinkerglass_boot", hboot)
        self.assertNotIn("service sd_tinkerglass_boot /system/bin/sh /cache/sd_tinkerglass_boot.sh", hs)
        lower = hooked.decode("utf-8").lower()
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, lower)
        # Profile custom_os boot values are honored when passed directly.
        prof_hook = generate_sd_init_rc(
            LIVE_STOCK, bp, custom_os_hook=profile.data["custom_os"]
        )
        self.assertIn(header, _read_sections(prof_hook))


@unittest.skipUnless(
    all((LIVE_STOCK / name).is_file() for name in INITRAMFS_REQUIRED) and ZIG.is_file(),
    "live G3 stock artifacts or Zig toolchain not present",
)
class G3PreloadCompileTests(unittest.TestCase):
    def test_compiled_preload_contract_and_initramfs_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            so_path = tmp_path / "g3_custom_os.so"
            data = compile_custom_os_preload(ZIG, so_path)
            self.assertTrue(data.startswith(b"\x7fELF"))
            self.assertEqual(so_path.stat().st_mode & 0o777, 0o644)
            from elftools.elf.elffile import ELFFile

            with so_path.open("rb") as handle:
                elf = ELFFile(handle)
                self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
                self.assertEqual(elf.header["e_type"], "ET_DYN")
                init_array = elf.get_section_by_name(".init_array")
                self.assertIsNotNone(init_array)
                self.assertGreater(init_array["sh_size"], 0)
                for segment in elf.iter_segments():
                    if segment["p_type"] == "PT_LOAD":
                        self.assertNotEqual(segment["p_flags"] & 0x3, 0x3)
                dynsym = elf.get_section_by_name(".dynsym")
                imports = [
                    sym.name for sym in dynsym.iter_symbols()
                    if sym.name and sym["st_shndx"] == "SHN_UNDEF"
                ]
                self.assertEqual(imports, [])
                self.assertIn(b"/proc/self/environ", data)
            binary = so_path.read_bytes()
            for name in ("tinkerglass", "raven", "n3_custom_os", "N3_CUSTOM_OS"):
                self.assertNotIn(name.encode(), binary)

            if ALPINE.is_file():
                profile = load_profile(PROFILES / "g3-38460.json")
                bp = profile_from_core(profile)
                from odji_sd_builder.core.cpio import read_cpio_newc
                from odji_sd_builder.plugins.g3.initramfs import build_initramfs

                archive, configs, meta = build_initramfs(
                    LIVE_STOCK,
                    "11111111-2222-3333-4444-555555555555",
                    "a" * 32,
                    "b" * 32,
                    ZIG,
                    ALPINE,
                    tmp_path / "cache",
                    profile=bp,
                    custom_os_hook=True,
                )
                self.assertTrue(meta["custom_os_hook_enabled"])
                self.assertEqual(meta["custom_os_trigger"], "sd_os_handoff")
                entries = read_cpio_newc(archive)
                self.assertEqual(entries["g3-dvr-init.rc"][1], configs["sdsvc.x"])
                sections = _read_sections(configs["sdsvc.x"])
                self.assertIn("service g3_custom_os /system/bin/dji_glasses", sections)
                self.assertEqual(
                    sections["on sd_os_handoff"],
                    ["setprop sys.g3_sd_os.handoff_ready 1", "start g3_custom_os"],
                )
                bootstrap = entries["init"][1].decode("ascii")
                self.assertIn(configs["sdsvc.x"] and sha256(configs["sdsvc.x"]), bootstrap)
                self.assertIn(".g3-android-38460", bootstrap)
                self.assertNotIn(".g3-android-35808", bootstrap)


if __name__ == "__main__":
    unittest.main()
