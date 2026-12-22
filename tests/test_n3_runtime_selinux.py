"""Host tests for the N3 opt-in runtime SELinux helper option."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from odji_sd_builder.core.plugin_api import BuildError, BuildOptions
from odji_sd_builder.plugins.n3 import runtime_selinux
from odji_sd_builder.plugins.n3.constants import build_n3_profile
from odji_sd_builder.plugins.n3.payload import resolve_runtime_selinux_option
from odji_sd_builder.plugins.n3.plugin import N3Plugin
from odji_sd_builder.profile import load_profile

REPO = Path(__file__).resolve().parents[1]
PROFILE = REPO / "profiles" / "n3-29024.json"
TEMPLATES = REPO / "odji_sd_builder" / "plugins" / "n3" / "templates"
LOADER = TEMPLATES / "n3_selinux_load.sh"
MOD = TEMPLATES / "n3_selinux_mod.c"
DMSLICE = TEMPLATES / "n3_selinux_dmslice.c"


def _write_exec(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _render_loader(path: Path) -> None:
    text = LOADER.read_text(encoding="utf-8")
    for marker, value in {
        "@DEVICE@": "e3t_zv300",
        "@BUILD@": "29024",
        "@ROOT_UUID@": "11111111-2222-4333-8444-555555555555",
        "@SUBTREE@": ".n3-android-29024",
    }.items():
        text = text.replace(marker, value)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class RuntimeSelinuxOptionTests(unittest.TestCase):
    def test_option_is_opt_in_and_fails_closed(self) -> None:
        self.assertFalse(resolve_runtime_selinux_option({}))
        self.assertTrue(resolve_runtime_selinux_option({"runtime_selinux": "1"}))
        self.assertTrue(resolve_runtime_selinux_option({"runtime_selinux": True}))
        self.assertFalse(resolve_runtime_selinux_option({"runtime_selinux": "0"}))
        for bad in ({"runtime_selinux": "maybe"}, {"runtime_selinux": 2}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_runtime_selinux_option(bad)

    def test_plan_reports_opt_in_outputs_and_fails_closed(self) -> None:
        profile = load_profile(PROFILE)
        build_profile = build_n3_profile(profile)
        paths = SimpleNamespace(
            stock_dir=Path("/nonexistent/stock"), alpine_initramfs=None
        )
        stock = {
            "stock_fdt_sha256": "fdt",
            "warm_kernel_sha256": "warm",
            "init_capture_sha256": "capture",
        }
        with (
            patch(
                "odji_sd_builder.plugins.n3.plugin.resolve_stock",
                return_value=paths,
            ),
            patch.object(
                N3Plugin, "_profile_and_paths", return_value=(build_profile, stock)
            ),
        ):
            default = N3Plugin().plan(
                profile,
                BuildOptions(
                    stock_dir=paths.stock_dir,
                    work_dir=Path("/tmp/w"),
                    out_dir=Path("/tmp/o"),
                    options={},
                ),
            )
            enabled = N3Plugin().plan(
                profile,
                BuildOptions(
                    stock_dir=paths.stock_dir,
                    work_dir=Path("/tmp/w"),
                    out_dir=Path("/tmp/o"),
                    options={"runtime_selinux": "1"},
                ),
            )
            with self.assertRaises(BuildError):
                N3Plugin().plan(
                    profile,
                    BuildOptions(
                        stock_dir=paths.stock_dir,
                        work_dir=Path("/tmp/w"),
                        out_dir=Path("/tmp/o"),
                        options={"runtime_selinux": "maybe"},
                    ),
                )
        self.assertIsNone(default["runtime_selinux"])
        plan = enabled["runtime_selinux"]
        self.assertEqual(plan["mode"], "host-only-runtime-selinux")
        for name in runtime_selinux.output_names():
            self.assertIn(name, enabled["outputs"])
            self.assertIn(name, plan["outputs"])
        self.assertIn("no /system or eMMC writes", plan["safety"])

    def test_templates_keep_attribution_and_safety(self) -> None:
        mod = MOD.read_text(encoding="utf-8")
        dm = DMSLICE.read_text(encoding="utf-8")
        loader = LOADER.read_text(encoding="utf-8")
        for src in (mod, dm):
            self.assertIn("SPDX-License-Identifier: MIT", src)
            self.assertIn("LAP87/OpenDJI", src)
            self.assertIn("Copyright (c) 2026 LAP87", src)
        self.assertIn("MODULE_SIZE 0x380", mod)
        self.assertIn("MODULE_INIT_OFF 0x188", mod)
        self.assertIn("ECANCELED", mod)
        self.assertIn("VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver", mod)
        self.assertIn("DM_TABLE_LOAD", dm)
        self.assertIn("DM_DEV_SUSPEND", dm)
        for forbidden in (
            "vendor_2",
            "4444",
            "nc -ll",
            "device-mapper",
            "/dev/block/mmcblk0p2",
            "/dev/block/mmcblk1p2",
        ):
            self.assertNotIn(forbidden, loader)
        self.assertIn("mmcblk*p*", loader)
        self.assertIn("mount -t ext4 -o ro,noload,nosuid,nodev", loader)
        self.assertIn("insmod", loader)
        self.assertIn("N3_SELINUX_MODULE_DIR", loader)
        for name in runtime_selinux.output_names():
            self.assertTrue(name.startswith("runtime_selinux/"))
        self.assertEqual(runtime_selinux.UPSTREAM["license"], "MIT")
        self.assertEqual(runtime_selinux.UPSTREAM["pull_request"], 92)
        self.assertEqual(runtime_selinux.MODULE_LABEL, "u:object_r:system_file:s0")

    def test_loader_script_syntax(self) -> None:
        r = subprocess.run(["sh", "-n", str(LOADER)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class RuntimeSelinuxLoaderTests(unittest.TestCase):
    def _setup(
        self,
        root: Path,
        *,
        enforce: str = "1",
        device: str = "e3t_zv300",
        build: str = "29024",
    ) -> dict[str, Path]:
        (root / "sys/fs/selinux").mkdir(parents=True)
        (root / "dev/block").mkdir(parents=True)
        (root / "sys/fs/selinux/enforce").write_text(enforce + "\n", encoding="utf-8")
        bin_dir = root.parent / "bin"
        bin_dir.mkdir()
        calls = root.parent / "calls.log"
        script = root.parent / "n3_selinux_load.sh"
        _render_loader(script)
        _write_exec(
            bin_dir / "getprop",
            f"""
case "$1" in
  ro.product.device) echo "{device}" ;;
  ro.build.version.incremental) echo "{build}" ;;
esac
""",
        )
        _write_exec(
            bin_dir / "insmod",
            f"""
echo "insmod $1" >> "{calls}"
case "$1" in
  *permissive.ko) echo 0 > "{root}/sys/fs/selinux/enforce" ;;
  *enforcing.ko) echo 1 > "{root}/sys/fs/selinux/enforce" ;;
esac
exit 125
""",
        )
        _write_exec(
            bin_dir / "mount",
            f"""
echo "mount $*" >> "{calls}"
exit 0
""",
        )
        _write_exec(
            bin_dir / "umount",
            f"""
echo "umount $*" >> "{calls}"
exit 0
""",
        )
        _write_exec(
            bin_dir / "blkid",
            f"""
case "$1" in
  *mmcblk0p1) echo '$1: UUID="00000000-0000-4000-8000-000000000001" TYPE="vfat" LABEL="N3BOOT"' ;;
  *mmcblk0p2|*mmcblk1p2) echo '$1: UUID="11111111-2222-4333-8444-555555555555" TYPE="ext4" LABEL="N3ROOT"' ;;
  *) exit 2 ;;
esac
""",
        )
        return {"root": root, "bin": bin_dir, "calls": calls, "script": script}

    def _run(self, ctx: dict[str, Path], *args: str) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["N3_SELINUX_TEST_ROOT"] = str(ctx["root"])
        env["N3_SELINUX_TEST_PATH"] = f"{ctx['bin']}:/usr/bin:/bin"
        return subprocess.run(
            ["/bin/sh", str(ctx["script"]), *args],
            env=env, capture_output=True, text=True, timeout=15,
        )

    def test_enable_and_disable_from_card_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base / "root")
            mods = ctx["root"] / "data/n3/runtime_selinux"
            mods.mkdir(parents=True)
            (mods / "n3_selinux_permissive.ko").write_text("p", encoding="utf-8")
            (mods / "n3_selinux_enforcing.ko").write_text("e", encoding="utf-8")
            r = self._run(ctx, "enable")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SELinux: Permissive", r.stdout)
            self.assertEqual((ctx["root"] / "sys/fs/selinux/enforce").read_text().strip(), "0")
            calls = ctx["calls"].read_text()
            self.assertIn("insmod", calls)
            self.assertIn("n3_selinux_permissive.ko", calls)
            self.assertNotIn("mount", calls)
            r = self._run(ctx, "disable")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SELinux: Enforcing", r.stdout)
            self.assertEqual((ctx["root"] / "sys/fs/selinux/enforce").read_text().strip(), "1")
            r = self._run(ctx, "status")
            self.assertEqual(r.returncode, 0)
            self.assertIn("Enforcing", r.stdout)

    def test_already_in_target_mode_skips_module(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base / "root", enforce="0")
            r = self._run(ctx, "enable")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SELinux: Permissive", r.stdout)
            self.assertFalse(ctx["calls"].exists())

    def test_card_partition_mount_is_read_only_mmcblk0_sd_os(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base / "root")
            mount = ctx["root"] / "dev/n3_selinux_mnt/.n3-android-29024/data/n3/runtime_selinux"
            mount.mkdir(parents=True)
            (mount / "n3_selinux_permissive.ko").write_text("p", encoding="utf-8")
            # SD OS enumerates the card as mmcblk0; p1 is a different UUID and
            # must not be mistaken for N3ROOT.
            (ctx["root"] / "dev/block/mmcblk0p1").write_text("", encoding="utf-8")
            (ctx["root"] / "dev/block/mmcblk0p2").write_text("", encoding="utf-8")
            r = self._run(ctx, "enable")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("SELinux: Permissive", r.stdout)
            calls = ctx["calls"].read_text()
            self.assertIn(
                f"mount -t ext4 -o ro,noload,nosuid,nodev "
                f"{ctx['root']}/dev/block/mmcblk0p2 "
                f"{ctx['root']}/dev/n3_selinux_mnt",
                calls,
            )
            self.assertIn("umount", calls)
            self.assertNotIn("/system", calls)
            self.assertNotIn("mmcblk0p1", calls)

    def test_card_partition_scan_handles_stock_mmcblk1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base / "root")
            mount = ctx["root"] / "dev/n3_selinux_mnt/.n3-android-29024/data/n3/runtime_selinux"
            mount.mkdir(parents=True)
            (mount / "n3_selinux_permissive.ko").write_text("p", encoding="utf-8")
            (ctx["root"] / "dev/block/mmcblk1p2").write_text("", encoding="utf-8")
            r = self._run(ctx, "enable")
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = ctx["calls"].read_text()
            self.assertIn(
                f"mount -t ext4 -o ro,noload,nosuid,nodev "
                f"{ctx['root']}/dev/block/mmcblk1p2 "
                f"{ctx['root']}/dev/n3_selinux_mnt",
                calls,
            )

    def test_missing_module_and_wrong_target_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base / "root")
            r = self._run(ctx, "enable")
            self.assertEqual(r.returncode, 1)
            self.assertIn("not found", r.stderr)
            self.assertFalse(ctx["calls"].exists())

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base / "root", device="e3t_zv900")
            r = self._run(ctx, "enable")
            self.assertEqual(r.returncode, 2)
            self.assertIn("unsupported target", r.stderr)


@unittest.skipUnless(
    shutil.which("mke2fs") and shutil.which("debugfs"),
    "e2fsprogs tools not installed",
)
class RuntimeSelinuxImageTests(unittest.TestCase):
    def test_image_is_labelled_and_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            work = base / "work"
            work.mkdir()
            p_mod = base / "permissive.ko"
            e_mod = base / "enforcing.ko"
            p_mod.write_bytes(b"\x7fELF" + b"p" * 63)
            e_mod.write_bytes(b"\x7fELF" + b"e" * 63)
            modules = [(p_mod, "n3_selinux_permissive.ko"), (e_mod, "n3_selinux_enforcing.ko")]
            uuid = "12345678-1234-4234-8234-123456789abc"
            first = runtime_selinux._build_image(modules, base / "a.img", work, uuid)
            second = runtime_selinux._build_image(modules, base / "b.img", work, uuid)
            self.assertEqual(len(first), runtime_selinux.IMAGE_BYTES)
            self.assertEqual(first, second)
            label_at = 1024 + 0x78
            self.assertEqual(
                first[label_at:label_at + len(runtime_selinux.IMAGE_LABEL)],
                runtime_selinux.IMAGE_LABEL.encode("ascii"),
            )
            for name, content in (
                ("n3_selinux_permissive.ko", p_mod.read_bytes()),
                ("n3_selinux_enforcing.ko", e_mod.read_bytes()),
            ):
                image = str(base / "a.img")
                ea = subprocess.run(
                    ["debugfs", "-R", f"ea_list /{name}", image],
                    capture_output=True, text=True, check=True,
                ).stdout
                self.assertIn("security.selinux", ea)
                self.assertIn(runtime_selinux.MODULE_LABEL, ea)
                cat = subprocess.run(
                    ["debugfs", "-R", f"cat /{name}", image],
                    capture_output=True, check=True,
                ).stdout
                self.assertEqual(cat, content)

    def test_missing_stock_module_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            runtime_selinux._module_vermagic({}, "5.4.0")


if __name__ == "__main__":
    unittest.main()
