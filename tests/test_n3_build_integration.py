"""Host-only integration test: reproduce the validated N3 SD payload hashes.

Skipped automatically when the local (uncommitted) stock artifacts or Zig
toolchain used for validation are not present on this machine.
"""
from __future__ import annotations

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
from odji_sd_builder.plugins.n3 import configs as n3_configs

REPO = Path(__file__).resolve().parents[1]
HOME = Path.home()

ARCHIVE = HOME / "Projekt" / "opendji-archive" / "artifacts" / "zv300-0900"
ROOTFS = HOME / ".opendji-safe" / "zv300" / "gap_run" / "plaintext" / "p3" / "rootfs_initramfs" / "odji_rootfs"
CAPTURE = HOME / "goggles-backup" / "n3-early-capture-20261218" / "tg_early.bin"
KERNEL = Path("/tmp/opencode/n3-production-kernel.img")
STOCK_FDT = Path("/tmp/opencode/n3-live.dtb")
ALPINE = Path("/tmp/opencode/n3-bundle/cache/alpine-initramfs-virt-aarch64")
ZIG = Path("/tmp/opencode/toolchains/zig-x86_64-linux-0.15.2/zig")
OUT = Path("/tmp/opencode/odji-n3-test-out")
WORK = Path("/tmp/opencode/odji-n3-test-work")
STOCK = Path("/tmp/opencode/odji-n3-test-stock")

VALIDATED_ROOT_UUID = "b56472c3-6916-4d3f-9ad2-ddffd241993b"
VALIDATED_ATTEMPT = "a3c1d4a553214fc13d8aa5037b2b11f7"
VALIDATED_HASHES = {
    "Image": "499e8c61c4f39e73d4f3bad86fe5ef0fc029aee701cbaacf8066c0f69b951e62",
    "retail-ram.dtb": "0fb1ce83e53c7262b8339de5936a35d92efb4bf8d801770e94dfa928777bb8ec",
    "rootfs.cpio.gz": "b981084cf0302dde975ba276599a09177c1c456a498e3c87818c94810e128483",
    "bootargs": "bf4978c2d5b8e000a7d52068394e32579f3b7a5c8531627b36cd32a07427a8e6",
    "root_uuid": "34fcf6db246c5e6c2e487d7f0103f109946cae0fe0288d188368f2fd2b7e7332",
    "sd-mount": "ad31ca1229bdb3fdccdbc28de7f6a10d43696848b8f51545ccbfa44f747fc2f8",
    "n3dm": "2f605bb487b73988eeec587e1c04b4e41be20fb0fc2ef76d5e88639cae088004",
    "configs/sdsvc.x": "30bbe475c5ffba6e53af1379912dcce2f971dc06ed7a53688b9b0b7a3c91f096",
    "configs/sd_android_bootstrap.sh": "188e9639dbed6dadc33c421e50aa3a2e59f9ad4d02af229be552b617fa3f6ba9",
    "configs/fstab.e3t": "cb7a9a6772d8edb3eb4de6244da054d8c769950554962aa998ee90a29a4fae84",
    "configs/init.mount.rc": "4c600470af1c0287025e5993299f2af1f7f65971aa9b0de7a499fe0a684924bd",
    "configs/media_storage_conf.json": "aa2823ada28ca651e95df5bd523ffccf2c3eeb04ee76a5cb7be04962f3468b41",
    "configs/vold.fstab": "95b9e7acffb536be343b77897fe72128c06e124830dc0f8f2bff32f26d65dfb8",
    "configs/n3-vold.fstab": "95b9e7acffb536be343b77897fe72128c06e124830dc0f8f2bff32f26d65dfb8",
    "configs/sd_android_vold.sh": "00c51dfdc2edaf603fe2f2d6968e7ed9099e056932381d4d3141841f353f81cb",
    "configs/sd_android_vendor.sh": "c500781807a916497e2b314e0ccc949f21fcdf7346fd9d11b72366f72e815795",
}

HAVE_INPUTS = all(
    path.exists()
    for path in (ARCHIVE, ROOTFS, CAPTURE, KERNEL, STOCK_FDT, ALPINE, ZIG)
)


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@unittest.skipUnless(HAVE_INPUTS, "local N3 stock artifacts / Zig toolchain not present")
class N3LocalBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if STOCK.exists():
            shutil.rmtree(STOCK)
        (STOCK / "kernel").mkdir(parents=True)
        (STOCK / "fdt").mkdir(parents=True)
        (STOCK / "kernel" / "warm-kernel.img").symlink_to(KERNEL)
        (STOCK / "kernel" / "init-capture.bin").symlink_to(CAPTURE)
        (STOCK / "fdt" / "stock.dtb").symlink_to(STOCK_FDT)
        (STOCK / "system").symlink_to(ARCHIVE / "root")
        (STOCK / "vendor").symlink_to(ARCHIVE / "root_vendor")
        (STOCK / "rootfs").symlink_to(ROOTFS)
        (STOCK / "alpine-initramfs-virt-aarch64").symlink_to(ALPINE)
        shutil.rmtree(OUT, ignore_errors=True)
        shutil.rmtree(WORK, ignore_errors=True)
        cls.proc = subprocess.run(
            [
                sys.executable, "-m", "odji_sd_builder.cli", "build",
                "--profile", "n3-29024",
                "--stock", str(STOCK),
                "--out", str(OUT),
                "--work", str(WORK),
                "--root-uuid", VALIDATED_ROOT_UUID,
                "--zig", str(ZIG),
                "--json",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=240,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(STOCK, ignore_errors=True)

    def test_build_command_succeeded_and_matches_validated_hashes(self) -> None:
        self.assertEqual(
            self.proc.returncode, 0,
            f"build failed\nstdout:\n{self.proc.stdout}\nstderr:\n{self.proc.stderr}",
        )
        for name, expected in VALIDATED_HASHES.items():
            path = OUT / name
            self.assertTrue(path.is_file(), name)
            self.assertEqual(_sha256(path), expected, f"hash mismatch for {name}")
        result = json.loads(self.proc.stdout)
        self.assertEqual(result["profile"], "n3-29024")
        self.assertEqual(result["manifest"]["root_uuid"], VALIDATED_ROOT_UUID)
        self.assertEqual(result["manifest"]["attempt"], VALIDATED_ATTEMPT)
        self.assertEqual(result["manifest"]["selinux"], "permissive")
        self.assertIn("androidboot.selinux=permissive", result["manifest"]["bootargs"])
        self.assertNotIn("enforcing=1", result["manifest"]["bootargs"])
        for dropped in ("initcall_debug", "lsm=", "chip_sn=", "board_sn=", "production_sn=", "wifi_key="):
            self.assertNotIn(dropped, result["manifest"]["bootargs"])
        self.assertTrue(all(result["manifest"]["checks"].values()))

    def test_rootfs_membership_and_fail_closed_absence(self) -> None:
        entries = read_cpio_newc((OUT / "rootfs.cpio.gz").read_bytes())
        self.assertIn("init", entries)
        self.assertIn("bin/sd-mount", entries)
        self.assertIn("n3dm", entries)
        self.assertIn("n3-plat_file_contexts", entries)
        self.assertIn("n3-sdsvc.x", entries)
        self.assertEqual(entries["dev/console"][0], 0o020600)
        self.assertEqual(entries["dev/kmsg"][2], (1, 11))
        self.assertNotIn("vendor/firmware/iris", entries)

    def test_usb_composite_and_adb_triggers_are_idempotent(self) -> None:
        sdsvc = (OUT / "configs" / "sdsvc.x").read_bytes()
        sections = n3_configs.read_sections(sdsvc)
        udc = "/sys/kernel/config/usb_gadget/g1/UDC"
        config = "/sys/kernel/config/usb_gadget/g1/configs/c.1"
        prepare = sections["on n3-adb-prepare"]
        self.assertEqual(prepare[-1], "setprop sys.usb.config rndis,mass_storage,bulk,acm,adb")
        self.assertNotIn("setprop sys.usb.config adb", prepare)
        for event, links, maxpacket in (
            (
                "adb",
                ((1, "ffs.adb"),),
                False,
            ),
            (
                "rndis,mass_storage,bulk,acm,adb",
                (
                    (1, "rndis.0"), (2, "mass_storage.0"), (3, "ffs.bulk"),
                    (4, "ffs.bulk4"), (5, "ffs.bulk5"), (6, "ffs.bulk6"),
                    (7, "ffs.bulk1"), (8, "ffs.adb"),
                ),
                True,
            ),
            (
                "rndis,mass_storage,bulk,acm",
                (
                    (1, "rndis.0"), (2, "mass_storage.0"), (3, "ffs.bulk"),
                    (4, "ffs.bulk4"), (5, "ffs.bulk5"), (6, "ffs.bulk6"),
                    (7, "ffs.bulk1"),
                ),
                True,
            ),
        ):
            actions = sections[f"on property:sys.usb.config={event}"]
            unbind = actions.index(f'write {udc} ""')
            removes = [actions.index(f"rm {config}/f{i}") for i in range(1, 9)]
            config_write = actions.index(f'write {config}/strings/0x409/configuration "{event}"')
            symlinks = [
                actions.index(
                    f"symlink /sys/kernel/config/usb_gadget/g1/functions/{fn} {config}/f{idx}"
                )
                for idx, fn in links
            ]
            bind = actions.index(f'write {udc} "f9100000.usb"')
            state = actions.index("setprop sys.usb.state ${sys.usb.config}")
            self.assertLess(unbind, min(removes))
            self.assertLess(max(removes), config_write)
            if maxpacket:
                maxpacket_write = actions.index(
                    "write /sys/kernel/config/usb_gadget/g1/functions/ffs.bulk4/maxpacket "
                    '"65536"'
                )
                self.assertLess(config_write, maxpacket_write)
                self.assertLess(maxpacket_write, min(symlinks))
            else:
                self.assertLess(config_write, min(symlinks))
            self.assertLess(max(symlinks), bind)
            self.assertLess(bind, state)
            self.assertIn("wait /sys/class/udc/f9100000.usb 5", actions)
            self.assertLess(
                actions.index("wait /sys/class/udc/f9100000.usb 5"), unbind
            )
            if event == "adb":
                self.assertIn("start adbd", actions)
                self.assertIn("wait /dev/usb-ffs/adb/ep2 5", actions)
                self.assertLess(
                    actions.index("wait /dev/usb-ffs/adb/ep2 5"), unbind
                )
            if "rndis" in event:
                for service in (
                    "usb_bulk_raw", "usb_bulk_raw_04", "usb_bulk_raw_05",
                    "usb_bulk_raw_06", "usb_bulk_raw_01",
                ):
                    self.assertIn(f"start {service}", actions)
                    self.assertLess(actions.index(f"start {service}"), unbind)
                for path in (
                    "/dev/usb-ffs/bulk/ep2", "/dev/usb-ffs/bulk4/ep2",
                    "/dev/usb-ffs/bulk5/ep2", "/dev/usb-ffs/bulk6/ep2",
                    "/dev/usb-ffs/bulk1/ep2",
                ):
                    wait = f"wait {path} 5"
                    self.assertIn(wait, actions)
                    self.assertLess(actions.index(wait), unbind)
            if event.endswith("adb"):
                self.assertIn("start adbd", actions)
                self.assertIn("wait /dev/usb-ffs/adb/ep2 5", actions)

    def test_default_build_has_no_custom_os_hook(self) -> None:
        sdsvc = (OUT / "configs" / "sdsvc.x").read_bytes()
        sections = n3_configs.read_sections(sdsvc)
        self.assertEqual(
            sections["on sd_os_handoff"], ["setprop sys.n3_sd_os.handoff_ready 1"]
        )
        self.assertFalse(any(h.startswith("service n3_custom_os ") for h in sections))
        text = sdsvc.decode("utf-8").lower()
        for token in ("tinkerglass", "raven", "ld_preload", "n3_custom_os"):
            self.assertNotIn(token, text)
        boot = sections["on boot"]
        self.assertLess(
            boot.index("setprop dji.glasses_service 1"),
            boot.index("trigger sd_os_handoff"),
        )
        manifest = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("custom_os_hook", manifest)
        self.assertFalse((OUT / "n3_custom_os.so").exists())

    def test_invalid_custom_os_hook_option_fails_closed(self) -> None:
        for option, needle in (
            ("custom_os_hook=maybe", "custom_os"),
            ("selinux=disabled", "selinux"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "out"
                proc = subprocess.run(
                    [
                        sys.executable, "-m", "odji_sd_builder.cli", "build",
                        "--profile", "n3-29024",
                        "--stock", str(STOCK),
                        "--out", str(out),
                        "--root-uuid", VALIDATED_ROOT_UUID,
                        "--zig", str(ZIG),
                        "--option", option,
                        "--json",
                    ],
                    cwd=REPO,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(needle, proc.stderr)
                self.assertFalse((out / "n3_custom_os.so").exists())

    def test_validate_stock_cli_on_local_artifacts(self) -> None:
        proc = subprocess.run(
            [
                sys.executable, "-m", "odji_sd_builder.cli", "validate-stock",
                "--profile", "n3-29024", "--stock", str(STOCK), "--json",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["verified"])
        self.assertEqual(report["kernel_release"], "5.4.123-rt59-g9f5c230d0af7-ab29024")
        self.assertEqual(report["modules"], 54)
        self.assertEqual(report["init_rc_files"], 29)

    def test_tampered_stock_copy_fails_closed(self) -> None:
        # Use a small subset of the real layout with one corrupt file: the
        # validator must fail on a hash mismatch rather than building anything.
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp)
            (fake / "kernel").mkdir()
            (fake / "fdt").mkdir()
            (fake / "kernel" / "warm-kernel.img").write_bytes(b"not-a-kernel")
            (fake / "kernel" / "init-capture.bin").write_bytes(b"bad")
            (fake / "fdt" / "stock.dtb").write_bytes(b"bad")
            (fake / "system").mkdir()
            (fake / "vendor").mkdir()
            (fake / "rootfs").mkdir()
            for name in ("init", "init.rc", "init.devtmpfs.rc", "init.environ.rc", "logo"):
                (fake / "rootfs" / name).write_bytes(b"bad")
            proc = subprocess.run(
                [
                    sys.executable, "-m", "odji_sd_builder.cli", "validate-stock",
                    "--profile", "n3-29024", "--stock", str(fake),
                ],
                cwd=REPO,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertNotEqual(proc.returncode, 0)


@unittest.skipUnless(HAVE_INPUTS, "local N3 stock artifacts / Zig toolchain not present")
class N3LocalHookBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="odji-n3-hook-"))
        cls.stock = cls.tmp / "stock"
        cls.out = cls.tmp / "out"
        cls.work = cls.tmp / "work"
        (cls.stock / "kernel").mkdir(parents=True)
        (cls.stock / "fdt").mkdir(parents=True)
        (cls.stock / "kernel" / "warm-kernel.img").symlink_to(KERNEL)
        (cls.stock / "kernel" / "init-capture.bin").symlink_to(CAPTURE)
        (cls.stock / "fdt" / "stock.dtb").symlink_to(STOCK_FDT)
        (cls.stock / "system").symlink_to(ARCHIVE / "root")
        (cls.stock / "vendor").symlink_to(ARCHIVE / "root_vendor")
        (cls.stock / "rootfs").symlink_to(ROOTFS)
        (cls.stock / "alpine-initramfs-virt-aarch64").symlink_to(ALPINE)
        cls.proc = subprocess.run(
            [
                sys.executable, "-m", "odji_sd_builder.cli", "build",
                "--profile", "n3-29024",
                "--stock", str(cls.stock),
                "--out", str(cls.out),
                "--work", str(cls.work),
                "--root-uuid", VALIDATED_ROOT_UUID,
                "--zig", str(ZIG),
                "--option", "custom_os_hook=1",
                "--option", "verify_parity=0",
                "--json",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=240,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_hook_build_succeeded_and_sdsvc_contract(self) -> None:
        self.assertEqual(
            self.proc.returncode, 0,
            f"build failed\nstdout:\n{self.proc.stdout}\nstderr:\n{self.proc.stderr}",
        )
        sdsvc = (self.out / "configs" / "sdsvc.x").read_bytes()
        sections = n3_configs.read_sections(sdsvc)
        header = "service n3_custom_os /system/bin/dji_glasses"
        self.assertIn(header, sections)
        self.assertEqual(
            sections[header],
            [
                "user root",
                "group root system input",
                "disabled",
                "oneshot",
                "setenv PATH /system/bin:/system/xbin:/vendor/bin",
                "setenv LD_PRELOAD /vendor/n3_custom_os.so",
                "setenv N3_CUSTOM_OS 1",
                "setenv N3_CUSTOM_OS_SCRIPT /data/n3/custom_os_handoff.sh",
            ],
        )
        self.assertEqual(
            sections["on sd_os_handoff"],
            ["setprop sys.n3_sd_os.handoff_ready 1", "start n3_custom_os"],
        )
        self.assertIn("service dji_glasses /system/bin/dji_glasses -g -f", sections)
        self.assertEqual(sections["on property:dji.glasses_service=1"], ["start dji_glasses"])
        boot = sections["on boot"]
        self.assertLess(
            boot.index("setprop dji.glasses_service 1"),
            boot.index("trigger sd_os_handoff"),
        )
        lower = sdsvc.decode("utf-8").lower()
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, lower)
        # Rootfs/bootstrap copies must track the generated sdsvc.x.
        import hashlib

        sdsvc_sha = hashlib.sha256(sdsvc).hexdigest().encode()
        bootstrap = (self.out / "configs" / "sd_android_bootstrap.sh").read_bytes()
        self.assertIn(sdsvc_sha, bootstrap)
        entries = read_cpio_newc((self.out / "rootfs.cpio.gz").read_bytes())
        self.assertEqual(entries["n3-sdsvc.x"][1], sdsvc)

    def test_hook_preload_asset_and_manifest(self) -> None:
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        so_path = self.out / "n3_custom_os.so"
        self.assertTrue(so_path.is_file())
        self.assertEqual(so_path.stat().st_mode & 0o777, 0o644)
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
            # Freestanding preload reads /proc/self/environ itself; it must not
            # depend on a libc `environ` symbol at constructor time.
            self.assertNotIn("environ", imports)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["selinux"], "permissive")
        self.assertIn("androidboot.selinux=permissive", manifest["bootargs"])
        self.assertNotIn("enforcing=1", manifest["bootargs"])
        hook = manifest["custom_os_hook"]
        self.assertEqual(hook["service"], "n3_custom_os")
        self.assertEqual(hook["carrier"], "/system/bin/dji_glasses")
        self.assertEqual(hook["preload"], "/vendor/n3_custom_os.so")
        self.assertEqual(hook["preload_output"], "n3_custom_os.so")
        self.assertEqual(hook["preload_mode"], "0644")
        self.assertEqual(hook["preload_sha256"], _sha256(so_path))
        self.assertEqual(hook["script"], "/data/n3/custom_os_handoff.sh")
        self.assertEqual(hook["trigger"], "sd_os_handoff")
        self.assertEqual(manifest["files"]["n3_custom_os.so"]["sha256"], _sha256(so_path))
        checksums = (self.out / "checksums.sha256").read_text(encoding="utf-8")
        self.assertIn(f"{_sha256(so_path)}  n3_custom_os.so", checksums)
        result = json.loads(self.proc.stdout)
        self.assertIn("n3_custom_os.so", result["files"])


ENV_STOCK = os.environ.get("ODJI_N3_STOCK_DIR")
ENV_ZIG = os.environ.get("ODJI_ZIG")
HAVE_AUTOBOOT_INPUTS = bool(
    ENV_STOCK and ENV_ZIG and Path(ENV_STOCK).is_dir() and Path(ENV_ZIG).is_file()
)


@unittest.skipUnless(
    HAVE_AUTOBOOT_INPUTS,
    "set ODJI_N3_STOCK_DIR and ODJI_ZIG to run N3 autoboot bundle integration test",
)
class N3LocalAutobootBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="odji-n3-autoboot-test-"))
        cls.out = cls.tmp / "out"
        cls.work = cls.tmp / "work"
        cls.proc = subprocess.run(
            [
                sys.executable, "-m", "odji_sd_builder.cli", "build",
                "--profile", "n3-29024",
                "--stock", ENV_STOCK,
                "--out", str(cls.out),
                "--work", str(cls.work),
                "--root-uuid", VALIDATED_ROOT_UUID,
                "--zig", ENV_ZIG,
                "--option", "verify_parity=0",
                "--option", "autoboot=1",
                "--json",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=240,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_autoboot_bundle_assets_elf_and_checksums(self) -> None:
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        ab_dir = self.out / "autoboot"
        so_path = ab_dir / "n3sd.so"
        sh_path = ab_dir / "n3sd_autoboot.sh"
        rc_path = ab_dir / "n3sd_boot.rc"
        tag_path = ab_dir / "trigger" / "upgrade_info"
        blk_path = ab_dir / "trigger" / "UP_INFO_BLK_UP_TEST_SAVED_CMD"
        for p in (so_path, sh_path, rc_path, tag_path, blk_path):
            self.assertTrue(p.is_file(), str(p))
        with so_path.open("rb") as handle:
            elf = ELFFile(handle)
            self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
            self.assertEqual(elf.header["e_type"], "ET_DYN")
            self.assertGreater(elf.get_section_by_name(".init_array")["sh_size"], 0)
            for seg in elf.iter_segments():
                if seg["p_type"] == "PT_LOAD":
                    self.assertNotEqual(seg["p_flags"] & 0x3, 0x3)
        r = subprocess.run(["sh", "-n", str(sh_path)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        sh_text = sh_path.read_text(encoding="utf-8")
        for token in ("@ROOT_UUID@", "@FIXTURE@", "@DEVICE@", "@BUILD@"):
            self.assertNotIn(token, sh_text)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["autoboot"]["device"], "e3t_zv300")
        self.assertEqual(manifest["autoboot"]["build"], "29024")
        self.assertEqual(manifest["files"]["autoboot/n3sd.so"]["sha256"], _sha256(so_path))
        self.assertEqual(manifest["files"]["bootargs"]["sha256"], VALIDATED_HASHES["bootargs"])
        self.assertEqual(
            manifest["files"]["retail-ram.dtb"]["sha256"],
            VALIDATED_HASHES["retail-ram.dtb"],
        )


@unittest.skipUnless(
    HAVE_AUTOBOOT_INPUTS,
    "set ODJI_N3_STOCK_DIR and ODJI_ZIG to run N3 runtime SELinux bundle integration test",
)
class N3LocalRuntimeSelinuxBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="odji-n3-runtime-selinux-test-"))
        cls.out = cls.tmp / "out"
        cls.work = cls.tmp / "work"
        cls.proc = subprocess.run(
            [
                sys.executable, "-m", "odji_sd_builder.cli", "build",
                "--profile", "n3-29024",
                "--stock", ENV_STOCK,
                "--out", str(cls.out),
                "--work", str(cls.work),
                "--root-uuid", VALIDATED_ROOT_UUID,
                "--zig", ENV_ZIG,
                "--option", "verify_parity=0",
                "--option", "runtime_selinux=1",
                "--json",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=240,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_runtime_selinux_artifacts_elf_labels_and_manifest(self) -> None:
        self.assertEqual(
            self.proc.returncode, 0,
            f"build failed\nstdout:\n{self.proc.stdout}\nstderr:\n{self.proc.stderr}",
        )
        directory = self.out / "runtime_selinux"
        permissive = directory / "n3_selinux_permissive.ko"
        enforcing = directory / "n3_selinux_enforcing.ko"
        dmslice = directory / "n3_selinux_dmslice"
        image = directory / "n3_selinux.img"
        loader = directory / "n3_selinux_load.sh"
        for path in (permissive, enforcing, dmslice, image, loader):
            self.assertTrue(path.is_file(), str(path))
        self.assertEqual(permissive.stat().st_size, enforcing.stat().st_size)
        self.assertNotEqual(_sha256(permissive), _sha256(enforcing))
        for path in (permissive, enforcing):
            with path.open("rb") as handle:
                elf = ELFFile(handle)
                self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
                self.assertEqual(elf.header["e_type"], "ET_REL")
                self.assertIsNotNone(elf.get_section_by_name(".gnu.linkonce.this_module"))
                plt = elf.get_section_by_name(".plt")
                self.assertIsNotNone(plt)
                self.assertEqual(plt["sh_type"], "SHT_NOBITS")
                self.assertEqual(int(plt["sh_flags"]) & 0x7, 0x3)
                self.assertEqual(int(plt["sh_addralign"]), 1)
                modinfo = elf.get_section_by_name(".modinfo").data()
                self.assertIn(b"name=n3_selinux_mod\x00", modinfo)
                self.assertIn(b"license=MIT\x00", modinfo)
                self.assertIn(b"vermagic=", modinfo)
        with dmslice.open("rb") as handle:
            elf = ELFFile(handle)
            self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
            self.assertEqual(elf.header["e_type"], "ET_EXEC")
            self.assertFalse(any(seg["p_type"] == "PT_INTERP" for seg in elf.iter_segments()))
        self.assertEqual(image.stat().st_size, 4 << 20)
        loader_text = loader.read_text(encoding="utf-8")
        for token in ("@DEVICE@", "@BUILD@", "@ROOT_UUID@", "@SUBTREE@"):
            self.assertNotIn(token, loader_text)
        self.assertIn(VALIDATED_ROOT_UUID, loader_text)
        r = subprocess.run(["sh", "-n", str(loader)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        runtime = manifest["runtime_selinux"]
        self.assertEqual(runtime["device"], "e3t_zv300")
        self.assertEqual(runtime["build"], "29024")
        self.assertEqual(runtime["root_uuid"], VALIDATED_ROOT_UUID)
        self.assertEqual(runtime["module_label"], "u:object_r:system_file:s0")
        self.assertEqual(runtime["image_label"], "n3_selinux")
        self.assertEqual(runtime["modules"]["permissive"]["sha256"], _sha256(permissive))
        self.assertEqual(runtime["modules"]["enforcing"]["sha256"], _sha256(enforcing))
        self.assertEqual(runtime["loader"]["sha256"], _sha256(loader))
        self.assertEqual(runtime["image"]["sha256"], _sha256(image))
        self.assertFalse(runtime["safety"]["writes_system"])
        self.assertFalse(runtime["safety"]["writes_emmc"])
        self.assertFalse(runtime["safety"]["tcp_shell"])
        checksums = (self.out / "checksums.sha256").read_text(encoding="utf-8")
        for name in (
            "runtime_selinux/n3_selinux_permissive.ko",
            "runtime_selinux/n3_selinux_enforcing.ko",
            "runtime_selinux/n3_selinux_dmslice",
            "runtime_selinux/n3_selinux.img",
            "runtime_selinux/n3_selinux_load.sh",
        ):
            self.assertIn(name, checksums)
            self.assertIn(name, manifest["files"])
        if shutil.which("mke2fs") and shutil.which("debugfs"):
            ea = subprocess.run(
                ["debugfs", "-R", "ea_list /n3_selinux_permissive.ko", str(image)],
                capture_output=True, text=True, check=True,
            ).stdout
            self.assertIn("security.selinux", ea)
            self.assertIn("u:object_r:system_file:s0", ea)


if __name__ == "__main__":
    unittest.main()
