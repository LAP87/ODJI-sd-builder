"""Host-only integration test: reproduce the validated N3 SD payload hashes.

Skipped automatically when the local (uncommitted) stock artifacts or Zig
toolchain used for validation are not present on this machine.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from odji_sd_builder.core.cpio import read_cpio_newc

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
    "retail-ram.dtb": "a18fedbc083149b273909f486df7e9fa5709c2e17f5594d8a5357cc4bb1d22e5",
    "rootfs.cpio.gz": "f7c161baa10959b9093e43e6a01b010a5c5255cc29bc24e1b440bf58774ade43",
    "bootargs": "dc33550c8f80f5376d90e2dd039f574e9ef645096b5ad070ace50524baa531ed",
    "root_uuid": "34fcf6db246c5e6c2e487d7f0103f109946cae0fe0288d188368f2fd2b7e7332",
    "sd-mount": "ad31ca1229bdb3fdccdbc28de7f6a10d43696848b8f51545ccbfa44f747fc2f8",
    "n3dm": "2f605bb487b73988eeec587e1c04b4e41be20fb0fc2ef76d5e88639cae088004",
    "manifest.json": "8d081e046dadc33c763a5520025ef05feba27a874df515389a99259f09d02168",
    "payload.sha256": "a1756872c7420d21f6bc94f9ba45f52bb21bec2242692df98c0a20adcd1f70ba",
    "payload-report.json": "ab9df5fc4573bcddcc4f7e17b209f26adaa44fd390984c43eb7e8995a503ed32",
    "checksums.sha256": "93109e14717f820be163fe12be846f9cc25abdc3a1c8c881e1de16fbcbeef445",
    "configs/sdsvc.x": "c33fd1ecc17f580fdaa9e6d8bf6373ab2af9492893329dc39c5dc1bead0f0598",
    "configs/sd_android_bootstrap.sh": "47f24f8ef84133b1ef393c6d835e952f34a2f59f6fcda940bb7b550cbf0937c5",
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


if __name__ == "__main__":
    unittest.main()
