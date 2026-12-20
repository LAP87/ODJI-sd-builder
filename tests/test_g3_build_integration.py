"""Host-only G3 38460 integration tests using live-extracted stock artifacts.

Skipped automatically when the local stock extraction (including the 576 KiB
pre-free .init capture), Zig toolchain or Alpine initramfs is not present.
No test in this module touches hardware or device partitions.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from elftools.elf.elffile import ELFFile

from odji_sd_builder.core.cpio import read_cpio_newc
from odji_sd_builder.plugins.g3.initramfs import _read_sections

REPO = Path(__file__).resolve().parents[1]
HOME = Path.home()
STOCK = Path(os.environ.get("ODJI_G3_STOCK", HOME / ".opendji-safe" / "g3-1600-live" / "extracted"))
ALPINE = Path(os.environ.get(
    "ODJI_G3_ALPINE", "/tmp/opencode/n3-bundle/cache/alpine-initramfs-virt-aarch64"
))


def _find_zig() -> Path | None:
    candidates = [
        os.environ.get("ZIG"),
        "/tmp/opencode/toolchains/zig-x86_64-linux-0.15.2/zig",
        shutil.which("zig"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


ZIG = _find_zig()
ROOT_UUID = "11111111-2222-3333-4444-555555555555"
ATTEMPT = "a" * 32
FIXTURE = "b" * 32

REQUIRED_STOCK = (
    "kernel_dump_full.img", "kernel_init.bin", "stock_live.dtb", "logo",
    "modules.sha256", "vendor_build.prop", "iris_firmware/iris6.fw",
    "stock_root/stock_init.rc", "stock_root/stock_init.devtmpfs.rc",
    "stock_root/stock_init.environ.rc",
    "stock_configs/product_config.sh", "stock_configs/dji.json",
    "stock_configs/fstab.e3t", "stock_configs/media_storage_conf.json",
    "system_init/dji_glasses.rc", "system_init/init.e3t.rc",
)
HAVE_INPUTS = (
    ZIG is not None
    and ALPINE.is_file()
    and all((STOCK / name).is_file() for name in REQUIRED_STOCK)
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_overlay(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    files = [
        ("/vendor/g3_custom_os.so", b"local-preload-placeholder", "0644", "u:object_r:vendor_file:s0"),
        ("/data/g3/custom_os_handoff.sh", b"#!/system/bin/sh\nexit 0\n", "0755", "u:object_r:system_data_file:s0"),
    ]
    entries = []
    for target, content, mode, label in files:
        src = target.lstrip("/")
        path = root / src
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        entries.append({
            "src": src,
            "target": target,
            "mode": mode,
            "uid": 0,
            "gid": 0,
            "label": label,
            "size": len(content),
            "sha256": _sha256(content),
        })
    manifest = {
        "schema_version": 1,
        "name": "g3-integration-overlay",
        "version": "0.1-local",
        "kind": "script",
        "provenance": {
            "source": "local synthetic integration fixture",
            "license": "MIT",
            "redistributable": True,
        },
        "dirs": [
            {"target": "/data/g3", "mode": "0771", "uid": 0, "gid": 0,
             "label": "u:object_r:system_data_file:s0"},
        ],
        "files": entries,
    }
    path = root / "overlay.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path


def _run_cli(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "odji_sd_builder.cli", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@unittest.skipUnless(HAVE_INPUTS, "local G3 38460 stock capture / Zig / Alpine initramfs not present")
class G3LocalBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="odji-g3-integration-"))
        cls.overlay = _write_overlay(cls.tmp / "overlay")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_validate_stock_cli_38460(self) -> None:
        proc = _run_cli(
            "validate-stock", "--profile", "g3-38460", "--stock", str(STOCK), "--json"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["verified"])
        self.assertEqual(report["profile"], "g3-38460")
        self.assertEqual(report["build"], "38460")
        self.assertEqual(report["kernel_release"], "5.4.123-rt59-g4d0cc6697013-ab38460")
        self.assertEqual(report["modules"], 28)
        self.assertTrue(report["custom_os_configured"])
        self.assertEqual(
            report["vendor_build_prop_sha256"],
            "ec214126d43eb01cbf921dd7503adce5a806d1b9ba96843ab7f4ff23bd9411c7",
        )

    def test_plan_default_and_custom_os_hook_38460(self) -> None:
        proc = _run_cli(
            "plan", "--profile", "g3-38460", "--stock", str(STOCK),
            "--out", str(self.tmp / "plan-out"), "--root-uuid", ROOT_UUID,
            "--option", "custom_os_hook=1",
            "--option", f"alpine_initramfs={ALPINE}",
            "--option", f"zig={ZIG}", "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan = json.loads(proc.stdout)
        self.assertEqual(plan["profile"], "g3-38460")
        self.assertEqual(plan["build"], "38460")
        self.assertEqual(plan["firmware_version"], "01.00.1600")
        self.assertEqual(plan["subtree"], "/.g3-android-38460")
        self.assertEqual(plan["custom_os_hook"]["service"], "g3_custom_os")
        self.assertEqual(plan["custom_os_hook"]["preload_output"], "g3_custom_os.so")
        self.assertIn("g3_custom_os.so", plan["outputs"])
        self.assertTrue(plan["custom_os"]["configured"])
        self.assertFalse(plan["custom_os"]["enabled"])
        self.assertEqual(plan["custom_os"]["boot"]["handoff_trigger"], "sd_os_handoff")
        self.assertTrue(plan["verified"]["verified"])

        with_overlay = _run_cli(
            "plan", "--profile", "g3-38460", "--stock", str(STOCK),
            "--out", str(self.tmp / "plan-overlay-out"), "--root-uuid", ROOT_UUID,
            "--overlay", str(self.overlay),
            "--option", f"alpine_initramfs={ALPINE}",
            "--option", f"zig={ZIG}", "--json",
        )
        self.assertEqual(with_overlay.returncode, 0, with_overlay.stderr)
        overlay_plan = json.loads(with_overlay.stdout)
        self.assertEqual(overlay_plan["custom_os_hook"]["service"], "g3_custom_os")
        self.assertTrue(overlay_plan["custom_os"]["enabled"])
        self.assertEqual(overlay_plan["custom_os"]["overlay"]["name"], "g3-integration-overlay")

        default_plan = _run_cli(
            "plan", "--profile", "g3-38460", "--stock", str(STOCK),
            "--out", str(self.tmp / "plan-default-out"), "--root-uuid", ROOT_UUID,
            "--option", f"alpine_initramfs={ALPINE}",
            "--option", f"zig={ZIG}", "--json",
        )
        self.assertEqual(default_plan.returncode, 0, default_plan.stderr)
        self.assertIsNone(json.loads(default_plan.stdout)["custom_os_hook"])

    def test_build_default_and_hook_with_overlay_38460(self) -> None:
        default_out = self.tmp / "default-out"
        proc = _run_cli(
            "build", "--profile", "g3-38460", "--stock", str(STOCK),
            "--out", str(default_out), "--work", str(self.tmp / "default-work"),
            "--root-uuid", ROOT_UUID, "--attempt", ATTEMPT,
            "--zig", str(ZIG), "--option", f"alpine_initramfs={ALPINE}", "--json",
            timeout=360,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        manifest = json.loads((default_out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["build"], "38460")
        self.assertEqual(manifest["profile_id"], "g3-38460")
        self.assertEqual(manifest["sd_android"]["subtree"], "/.g3-android-38460")
        self.assertNotIn("custom_os_hook", manifest)
        self.assertFalse((default_out / "g3_custom_os.so").exists())
        self.assertTrue(manifest["custom_os"]["configured"])
        self.assertFalse(manifest["custom_os"]["enabled"])
        sdsvc = (default_out / "sdsvc.x").read_bytes()
        sections = _read_sections(sdsvc)
        self.assertEqual(sections["on sd_os_handoff"], ["setprop sys.g3_sd_os.handoff_ready 1"])
        self.assertFalse(any(h.startswith("service g3_custom_os ") for h in sections))
        self.assertNotIn("ld_preload", sdsvc.decode().lower())
        self.assertIn("service interconnect_service /system/bin/interconnect_service", sections)
        entries = read_cpio_newc((default_out / "rootfs.cpio.gz").read_bytes())
        self.assertEqual(entries["g3-dvr-init.rc"][1], sdsvc)
        bootstrap = entries["init"][1].decode("ascii")
        self.assertIn(".g3-android-38460", bootstrap)
        self.assertNotIn(".g3-android-35808", bootstrap)
        self.assertIn(_sha256(sdsvc), bootstrap)
        self.assertIn("sdsvc.x", result["files"])

        hook_out = self.tmp / "hook-out"
        hook_proc = _run_cli(
            "build", "--profile", "g3-38460", "--stock", str(STOCK),
            "--out", str(hook_out), "--work", str(self.tmp / "hook-work"),
            "--root-uuid", ROOT_UUID, "--attempt", ATTEMPT,
            "--zig", str(ZIG), "--option", f"alpine_initramfs={ALPINE}",
            "--option", "custom_os_hook=1", "--overlay", str(self.overlay), "--json",
            timeout=360,
        )
        self.assertEqual(hook_proc.returncode, 0, hook_proc.stderr)
        hook_manifest = json.loads((hook_out / "manifest.json").read_text(encoding="utf-8"))
        so_path = hook_out / "g3_custom_os.so"
        self.assertTrue(so_path.is_file())
        self.assertEqual(so_path.stat().st_mode & 0o777, 0o644)
        so_bytes = so_path.read_bytes()
        self.assertEqual(hook_manifest["files"]["g3_custom_os.so"]["sha256"], _sha256(so_bytes))
        hook = hook_manifest["custom_os_hook"]
        self.assertEqual(hook["service"], "g3_custom_os")
        self.assertEqual(hook["carrier"], "/system/bin/dji_glasses")
        self.assertEqual(hook["preload"], "/vendor/g3_custom_os.so")
        self.assertEqual(hook["preload_output"], "g3_custom_os.so")
        self.assertEqual(hook["preload_mode"], "0644")
        self.assertEqual(hook["preload_sha256"], _sha256(so_bytes))
        self.assertEqual(hook["script"], "/data/g3/custom_os_handoff.sh")
        self.assertEqual(hook["trigger"], "sd_os_handoff")
        self.assertEqual(hook["marker_env"], "G3_CUSTOM_OS=1")
        self.assertTrue(hook_manifest["custom_os"]["enabled"])
        self.assertEqual(hook_manifest["custom_os"]["overlay"]["name"], "g3-integration-overlay")
        with so_path.open("rb") as handle:
            elf = ELFFile(handle)
            self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
            self.assertEqual(elf.header["e_type"], "ET_DYN")
            for segment in elf.iter_segments():
                if segment["p_type"] == "PT_LOAD":
                    self.assertNotEqual(segment["p_flags"] & 0x3, 0x3)
        hook_sdsvc = (hook_out / "sdsvc.x").read_bytes()
        hs = _read_sections(hook_sdsvc)
        header = "service g3_custom_os /system/bin/dji_glasses"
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
        hboot = hs["on boot"]
        self.assertIn("setprop dji.glasses_service 1", hboot)
        self.assertLess(hboot.index("setprop dji.glasses_service 1"), hboot.index("trigger sd_os_handoff"))
        self.assertNotIn("start sd_tinkerglass_boot", hboot)
        lower = hook_sdsvc.decode().lower()
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, lower)
        hook_entries = read_cpio_newc((hook_out / "rootfs.cpio.gz").read_bytes())
        self.assertEqual(hook_entries["g3-dvr-init.rc"][1], hook_sdsvc)
        self.assertIn(_sha256(hook_sdsvc), hook_entries["init"][1].decode("ascii"))
        self.assertIn("g3_custom_os.so", json.loads(hook_proc.stdout)["files"])

    def test_invalid_custom_os_options_fail_closed(self) -> None:
        for option, extra, needle in (
            ("custom_os_hook=maybe", [], "custom_os"),
            ("custom_os_hook=1", ["--overlay", str(self.tmp / "missing-overlay")], "overlay"),
        ):
            with self.subTest(option=option):
                out = self.tmp / f"bad-{abs(hash((option, tuple(extra))))}"
                proc = _run_cli(
                    "build", "--profile", "g3-38460", "--stock", str(STOCK),
                    "--out", str(out), "--root-uuid", ROOT_UUID,
                    "--attempt", ATTEMPT,
                    "--zig", str(ZIG), "--option", f"alpine_initramfs={ALPINE}",
                    "--option", option, *extra,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(needle, proc.stderr.lower())
                self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
