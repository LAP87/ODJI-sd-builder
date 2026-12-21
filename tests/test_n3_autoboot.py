"""Host unit tests for the N3 persistent autoboot template and preload contract."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
N3_TEMPLATES = REPO / "odji_sd_builder" / "plugins" / "n3" / "templates"
AUTOBOOT_SH = N3_TEMPLATES / "n3sd_autoboot.sh"
AUTOBOOT_C = N3_TEMPLATES / "n3_autoboot.c"

TEST_UUID = "11111111-2222-4333-8444-555555555555"
TEST_FIXTURE = "n3-sd-test-fixture-v1"
TEST_DEVICE = "e3t_zv300"
TEST_BUILD = "29024"
PAYLOAD = (
    "/system/bin/setprop ctl.loadrc /vendor/n3sd_boot.rc; "
    "/system/bin/setprop dji.n3sd.boot 1; : upgrade_test"
)
EXPECTED_TAG = f"upgrade_tag:client_saved_cmd_size\nvalue:0x{len(PAYLOAD):x}\n"


def _render_script(out_path: Path) -> str:
    text = AUTOBOOT_SH.read_text(encoding="utf-8")
    text = (
        text.replace("@ROOT_UUID@", TEST_UUID)
        .replace("@FIXTURE@", TEST_FIXTURE)
        .replace("@DEVICE@", TEST_DEVICE)
        .replace("@BUILD@", TEST_BUILD)
    )
    out_path.write_text(text, encoding="utf-8")
    out_path.chmod(0o755)
    return text


def _write_exec(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class N3AutobootScriptTests(unittest.TestCase):
    def _setup_env(
        self,
        base: Path,
        *,
        dev_style: str = "early",
        sd_present: bool = True,
        sdcard_mounted: bool = True,
        bad_hash: bool = False,
        disabled_card: bool = False,
        off_marker: bool = False,
        dryrun_marker: bool = False,
        bootmode: str = "0",
        kexec_loaded: str = "0",
        kexec_load_rc: int = 0,
        kexec_exec_rc: int = 0,
        device: str = TEST_DEVICE,
        build: str = TEST_BUILD,
        foreign_block: bytes | None = None,
        foreign_tag: bytes | None = None,
    ) -> dict[str, Path]:
        root = base / "root"
        bin_dir = base / "bin"
        bin_dir.mkdir(parents=True)
        calls = base / "calls.log"
        log = base / "auto.log"
        script = base / "n3sd_autoboot.sh"
        _render_script(script)

        # Core mock directories & kernel/proc files
        (root / "proc/sys/kernel/random").mkdir(parents=True)
        (root / "proc/self").mkdir(parents=True)
        (root / "sys/kernel").mkdir(parents=True)
        (root / "sys/devices/platform/soc/soc:bootmode").mkdir(parents=True)
        (root / "cache/upgrade_test").mkdir(parents=True)
        (root / "data/dji").mkdir(parents=True)
        (root / "dev").mkdir(parents=True)
        (root / "dev/block").mkdir(parents=True)
        (root / "proc/sys/kernel/random/boot_id").write_text("boot-test-1\n")
        (root / "sys/kernel/kexec_loaded").write_text(f"{kexec_loaded}\n")
        (root / "sys/devices/platform/soc/soc:bootmode/bootmode").write_text(f"{bootmode}\n")

        if sdcard_mounted:
            (root / "proc/self/mountinfo").write_text(
                "1 1 179:3 / /mnt/media_rw/sdcard0 rw - exfat /dev/mmcblk1p3 rw\n"
            )
        else:
            (root / "proc/self/mountinfo").write_text("")

        if off_marker:
            (root / "data/dji/n3sd_autoboot.off").write_text("")
        if dryrun_marker:
            (root / "data/dji/n3sd_autoboot.dryrun").write_text("")
        if foreign_block is not None:
            (root / "cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD").write_bytes(foreign_block)
        if foreign_tag is not None:
            (root / "cache/upgrade_test/upgrade_info").write_bytes(foreign_tag)

        # SD partition discovery layout
        card_src = base / "card_src"
        boot_src = card_src / ".n3-boot"
        boot_src.mkdir(parents=True)
        (card_src / "n3-sd-proof").write_text(TEST_FIXTURE)
        (boot_src / "Image").write_bytes(b"IMG")
        (boot_src / "retail-ram.dtb").write_bytes(b"DTB")
        (boot_src / "rootfs.cpio.gz").write_bytes(b"INITRD")
        (boot_src / "bootargs").write_text("console=secS0\n")
        (boot_src / "root_uuid").write_text(f"{TEST_UUID}\n")
        sums = []
        for name in ("Image", "retail-ram.dtb", "rootfs.cpio.gz", "bootargs", "root_uuid"):
            digest = hashlib.sha256((boot_src / name).read_bytes()).hexdigest()
            if bad_hash and name == "Image":
                digest = "0" * 64
            sums.append(f"{digest}  {name}\n")
        (boot_src / "payload.sha256").write_text("".join(sums))
        if disabled_card:
            (boot_src / "DISABLED").write_text("")

        if sd_present:
            for part in ("mmcblk1p2", "mmcblk1p3"):
                node = root / f"sys/bus/platform/devices/f9304000.dwsd0/mmc_host/mmc1/mmc1:0001/block/mmcblk1/{part}"
                node.mkdir(parents=True)
                (node / "partition").write_text(part[-1] + "\n")
                if dev_style == "early":
                    (root / "dev" / part).write_text("")
                else:
                    (root / "dev/block" / part).write_text("")

        # State files for mock commands
        props = base / "props.env"
        props.write_text(
            f"ro.product.device={device}\n"
            f"ro.build.version.incremental={build}\n"
            "init.svc.dji_glasses=running\n"
            "dji.glasses_service=1\n"
            "dji.media_player=1\n"
            "dji.media_server=1\n"
            "dji.arhome_service=1\n"
            "dji.audio_service=1\n"
            "dji.gfsk_agent_service=1\n"
            "dji.sdrs_agent_service=1\n"
            "dji.wlm_service=1\n"
            "dji.lte_service=\n"
        )

        # Mock commands in bin_dir
        _write_exec(
            bin_dir / "getprop",
            f"""
key="$1"
grep -m1 "^${{key}}=" "{props}" | cut -d= -f2- || true
""",
        )
        _write_exec(
            bin_dir / "setprop",
            f"""
echo "setprop $1=$2" >> "{calls}"
key="$1"; val="$2"
tmp="{props}.tmp"
grep -v "^${{key}}=" "{props}" > "$tmp" || true
printf '%s=%s\n' "$key" "$val" >> "$tmp"
case "$key" in
  dji.glasses_service)
    if [ "$val" = "0" ]; then
      grep -v "^init.svc.dji_glasses=" "$tmp" > "$tmp.2" || true
      echo "init.svc.dji_glasses=stopped" >> "$tmp.2"
      mv "$tmp.2" "$tmp"
    fi
    ;;
esac
mv "$tmp" "{props}"
""",
        )
        _write_exec(
            bin_dir / "blkid",
            f"""
case "$1" in
  *mmcblk1p2) echo '$1: UUID="{TEST_UUID}" TYPE="ext4" LABEL="N3ROOT"' ;;
  *mmcblk1p3) echo '$1: LABEL="N3VIDEO" TYPE="exfat"' ;;
  *) exit 2 ;;
esac
""",
        )
        _write_exec(
            bin_dir / "mount",
            f"""
echo "mount $*" >> "{calls}"
dst="$6"
mkdir -p "$dst"
cp -a "{card_src}/." "$dst/"
""",
        )
        _write_exec(
            bin_dir / "umount",
            f"""
echo "umount $*" >> "{calls}"
rm -rf "$1"/* "$1"/.[!.]* 2>/dev/null || true
""",
        )
        _write_exec(
            bin_dir / "test_hal_storage",
            f"""
echo "test_hal_storage $*" >> "{calls}"
case "$*" in
  *unmount*) : > "{root}/proc/self/mountinfo" ;;
  *mount*) echo "1 1 179:3 / /mnt/media_rw/sdcard0 rw - exfat /dev/mmcblk1p3 rw" > "{root}/proc/self/mountinfo" ;;
esac
""",
        )
        _write_exec(
            bin_dir / "kexec",
            f"""
echo "kexec $*" >> "{calls}"
case "$*" in
  *"-c -l"*)
    if [ "{kexec_load_rc}" -eq 0 ]; then echo 1 > "{root}/sys/kernel/kexec_loaded"; fi
    exit {kexec_load_rc}
    ;;
  *"-c -u"*)
    echo 0 > "{root}/sys/kernel/kexec_loaded"
    exit 0
    ;;
  *"-c -e"*)
    exit {kexec_exec_rc}
    ;;
esac
""",
        )
        return {"root": root, "bin": bin_dir, "calls": calls, "log": log, "script": script}

    def _run(self, env_paths: dict[str, Path]) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["N3SD_TEST_ROOT"] = str(env_paths["root"])
        env["N3SD_TEST_PATH"] = f"{env_paths['bin']}:/usr/bin:/bin"
        env["N3SD_LOG"] = str(env_paths["log"])
        env["N3SD_SETTLE_SECS"] = "0"
        env["N3SD_REARM_SECS"] = "0"
        return subprocess.run(
            ["/bin/sh", str(env_paths["script"])],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_rendered_script_syntax_and_static_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "n3sd_autoboot.sh"
            text = _render_script(script)
            r = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            for placeholder in ("@ROOT_UUID@", "@FIXTURE@", "@DEVICE@", "@BUILD@"):
                self.assertNotIn(placeholder, text)
            self.assertNotIn("kexec -p", text)
            self.assertNotIn("--load-panic", text)
            self.assertNotIn("ro.boot.init_rc", text)
            self.assertLess(
                text.index('sleep "${N3SD_REARM_SECS:-1}"'),
                text.index("if ! trigger_plant;"),
            )

    def test_happy_path_early_devtmpfs_and_dev_block(self) -> None:
        for style in ("early", "block"):
            with self.subTest(dev_style=style), tempfile.TemporaryDirectory() as td:
                ctx = self._setup_env(Path(td), dev_style=style)
                r = self._run(ctx)
                self.assertEqual(r.returncode, 0, r.stderr)
                calls = ctx["calls"].read_text()
                want_dev = "/dev/mmcblk1p2" if style == "early" else "/dev/block/mmcblk1p2"
                self.assertIn(f"mount -t ext4 -o ro,nosuid,nodev,noexec {ctx['root']}{want_dev}", calls)
                self.assertIn("kexec -c -l", calls)
                self.assertIn("--mem-min=0x5000000 --mem-max=0x1dffffff", calls)
                self.assertIn("kexec -c -e", calls)
                cache = ctx["root"] / "cache/upgrade_test"
                self.assertEqual((cache / "UP_INFO_BLK_UP_TEST_SAVED_CMD").read_text(), PAYLOAD)
                self.assertEqual((cache / "upgrade_info").read_text(), EXPECTED_TAG)

    def test_foreign_block_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(Path(td), foreign_block=b"echo foreign-ota")
            r = self._run(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn("foreign saved command pending", ctx["log"].read_text())
            self.assertEqual(
                (ctx["root"] / "cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD").read_bytes(),
                b"echo foreign-ota",
            )
            self.assertFalse(ctx["calls"].exists())

    def test_matching_block_with_foreign_tag_refused(self) -> None:
        foreign_tag = b"upgrade_tag:ota_pending\nvalue:0x1\n"
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(
                Path(td),
                foreign_block=PAYLOAD.encode("ascii"),
                foreign_tag=foreign_tag,
            )
            r = self._run(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn("foreign saved command pending", ctx["log"].read_text())
            self.assertEqual(
                (ctx["root"] / "cache/upgrade_test/upgrade_info").read_bytes(),
                foreign_tag,
            )
            self.assertFalse(ctx["calls"].exists())

    def test_off_marker_removes_own_trigger_but_preserves_foreign_tag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(
                Path(td),
                off_marker=True,
                foreign_block=PAYLOAD.encode("ascii"),
                foreign_tag=EXPECTED_TAG.encode("ascii"),
            )
            self._run(ctx)
            cache = ctx["root"] / "cache/upgrade_test"
            self.assertFalse((cache / "UP_INFO_BLK_UP_TEST_SAVED_CMD").exists())
            self.assertFalse((cache / "upgrade_info").exists())

        foreign_tag = b"upgrade_tag:ota_pending\nvalue:0x1\n"
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(
                Path(td),
                off_marker=True,
                foreign_block=PAYLOAD.encode("ascii"),
                foreign_tag=foreign_tag,
            )
            self._run(ctx)
            cache = ctx["root"] / "cache/upgrade_test"
            self.assertEqual((cache / "upgrade_info").read_bytes(), foreign_tag)

    def test_kill_switches_and_fallbacks_stay_stock(self) -> None:
        cases = (
            ("disabled_card", {"disabled_card": True}, "disabled by card marker"),
            ("dryrun", {"dryrun_marker": True}, "dryrun marker present"),
            ("no_sd", {"sd_present": False}, "N3ROOT UUID not found"),
            ("bad_hash", {"bad_hash": True}, "payload hash mismatch"),
            ("charger", {"bootmode": "1"}, "charger bootmode"),
            ("busy_slot", {"kexec_loaded": "1"}, "normal kexec slot already busy"),
        )
        for label, kwargs, expected_msg in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                ctx = self._setup_env(Path(td), **kwargs)
                r = self._run(ctx)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(expected_msg, ctx["log"].read_text())
                calls = ctx["calls"].read_text() if ctx["calls"].exists() else ""
                self.assertNotIn("kexec -c -e", calls)

    def test_wrong_device_or_build_does_not_arm_trigger(self) -> None:
        for kwargs in ({"device": "e3t_zv902"}, {"build": "99999"}):
            with self.subTest(**kwargs), tempfile.TemporaryDirectory() as td:
                ctx = self._setup_env(Path(td), **kwargs)
                r = self._run(ctx)
                self.assertEqual(r.returncode, 0)
                self.assertIn("unexpected stock device/build", ctx["log"].read_text())
                self.assertFalse(
                    (ctx["root"] / "cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD").exists()
                )

    def test_kexec_exec_return_cleans_up_without_clearing_empty_props(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(Path(td), kexec_exec_rc=1)
            r = self._run(ctx)
            self.assertEqual(r.returncode, 0)
            calls = ctx["calls"].read_text()
            self.assertIn("kexec -c -u", calls)
            self.assertIn("test_hal_storage -c 0 volume mount sdcard0", calls)
            self.assertIn("setprop dji.glasses_service=1", calls)
            self.assertNotIn("setprop dji.lte_service=\n", calls)

    def test_n3_autoboot_c_safety_contract(self) -> None:
        src = AUTOBOOT_C.read_text(encoding="utf-8")
        m_env = re.search(r"#define\s+MAX_ENV\s+(\d+)", src)
        m_buf = re.search(r"#define\s+MAX_ENVIRON\s+(\d+)", src)
        self.assertIsNotNone(m_env)
        self.assertIsNotNone(m_buf)
        self.assertGreaterEqual(int(m_env.group(1)), 256)
        self.assertGreaterEqual(int(m_buf.group(1)), 16384)
        idx_not_marked = src.index("if (!marked)")
        idx_overflow_exit = src.index("if (env_overflow")
        self.assertLess(idx_not_marked, idx_overflow_exit)
        self.assertIn("O_NOFOLLOW", src)
        self.assertIn("S_IFREG", src)
        self.assertIn("NR_fstat", src)
