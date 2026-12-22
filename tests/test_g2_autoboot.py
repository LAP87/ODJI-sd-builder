"""Host unit tests for the G2 persistent autoboot template and preload contract."""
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
G2_TEMPLATES = REPO / "odji_sd_builder" / "plugins" / "g2" / "templates"
AUTOBOOT_SH = G2_TEMPLATES / "g2sd_autoboot.sh"
AUTOBOOT_C = G2_TEMPLATES / "g2_autoboot.c"
AUTOBOOT_RC = G2_TEMPLATES / "g2sd_boot.rc"

TEST_UUID = "6e323139-3130-4e32-9000-000000001910"
TEST_FIXTURE = "g2-sd-test-fixture-v1"
TEST_DEVICE = "e3t_zv900"
TEST_BUILD = "19109"
PAYLOAD = (
    "/system/bin/setprop ctl.loadrc /vendor/g2sd_boot.rc; "
    "/system/bin/setprop dji.g2sd.boot 1; : upgrade_test"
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


class G2AutobootScriptTests(unittest.TestCase):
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
        script = base / "g2sd_autoboot.sh"
        _render_script(script)

        (root / "proc/sys/kernel/random").mkdir(parents=True)
        (root / "proc/self").mkdir(parents=True)
        (root / "sys/kernel").mkdir(parents=True)
        (root / "cache/upgrade_test").mkdir(parents=True)
        (root / "data/dji").mkdir(parents=True)
        (root / "dev/block").mkdir(parents=True)
        (root / "proc/sys/kernel/random/boot_id").write_text("boot-g2-1\n")
        (root / "sys/kernel/kexec_loaded").write_text(f"{kexec_loaded}\n")

        mountinfo_lines = [
            "1 1 179:24 / /mnt/media_rw/emulated rw - exfat /dev/block/mmcblk0p24 rw\n"
        ]
        if sdcard_mounted:
            mountinfo_lines.append(
                "2 1 179:3 / /mnt/media_rw/sdcard0 rw - exfat /dev/mmcblk1p3 rw\n"
            )
        (root / "proc/self/mountinfo").write_text("".join(mountinfo_lines))

        if off_marker:
            (root / "data/dji/g2sd_autoboot.off").write_text("")
        if dryrun_marker:
            (root / "data/dji/g2sd_autoboot.dryrun").write_text("")
        if foreign_block is not None:
            (root / "cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD").write_bytes(foreign_block)
        if foreign_tag is not None:
            (root / "cache/upgrade_test/upgrade_info").write_bytes(foreign_tag)

        card_src = base / "card_src"
        boot_src = card_src / ".g2-boot"
        boot_src.mkdir(parents=True)
        (card_src / "g2-sd-proof").write_text(TEST_FIXTURE)
        (boot_src / "Image").write_bytes(b"IMG")
        (boot_src / "retail-ram.dtb").write_bytes(b"DTB")
        (boot_src / "rootfs.cpio.gz").write_bytes(b"INITRD")
        (boot_src / "bootargs").write_text("console=ttyS0,921600\n")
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

        props = base / "props.env"
        props.write_text(
            f"ro.product.device={device}\n"
            f"ro.build.version.incremental={build}\n"
            "init.svc.dji_glasses=running\n"
            "dji.glasses_service=1\n"
            "dji.media_server=1\n"
            "dji.arhome_service=1\n"
            "dji.audio_service=1\n"
            "dji.wlm_service=1\n"
            "dji.lte_service=\n"
        )

        _write_exec(
            bin_dir / "getprop",
            f'key="$1"\ngrep -m1 "^${{key}}=" "{props}" | cut -d= -f2- || true\n',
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
  *mmcblk1p2) echo '$1: UUID="{TEST_UUID}" TYPE="ext4" LABEL="G2ROOT"' ;;
  *mmcblk1p3) echo '$1: LABEL="G2VIDEO" TYPE="exfat"' ;;
  *) exit 2 ;;
esac
""",
        )
        _write_exec(
            bin_dir / "mount",
            f'echo "mount $*" >> "{calls}"\ndst="$6"\nmkdir -p "$dst"\ncp -a "{card_src}/." "$dst/"\n',
        )
        _write_exec(
            bin_dir / "umount",
            f'echo "umount $*" >> "{calls}"\nrm -rf "$1"/* "$1"/.[!.]* 2>/dev/null || true\n',
        )
        _write_exec(
            bin_dir / "test_hal_storage",
            f"""
echo "test_hal_storage $*" >> "{calls}"
case "$*" in
  *unmount*)
    grep -v ' /mnt/media_rw/sdcard0 ' "{root}/proc/self/mountinfo" > "{root}/proc/self/mountinfo.tmp" || true
    mv "{root}/proc/self/mountinfo.tmp" "{root}/proc/self/mountinfo"
    ;;
  *mount*)
    echo "2 1 179:3 / /mnt/media_rw/sdcard0 rw - exfat /dev/mmcblk1p3 rw" >> "{root}/proc/self/mountinfo"
    ;;
esac
""",
        )
        _write_exec(
            bin_dir / "kexec",
            f"""
echo "kexec $*" >> "{calls}"
case "$*" in
  *"-c "*)
    echo "kexec: invalid option -- 'c'" >&2
    exit 1
    ;;
  *"-l"*)
    if [ "{kexec_load_rc}" -eq 0 ]; then echo 1 > "{root}/sys/kernel/kexec_loaded"; fi
    exit {kexec_load_rc}
    ;;
  *"-u"*)
    echo 0 > "{root}/sys/kernel/kexec_loaded"
    exit 0
    ;;
  *"-e"*)
    exit {kexec_exec_rc}
    ;;
esac
""",
        )
        return {"root": root, "bin": bin_dir, "calls": calls, "log": log, "script": script}

    def _run(self, env_paths: dict[str, Path]) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["G2SD_TEST_ROOT"] = str(env_paths["root"])
        env["G2SD_TEST_PATH"] = f"{env_paths['bin']}:/usr/bin:/bin"
        env["G2SD_LOG"] = str(env_paths["log"])
        env["G2SD_SETTLE_SECS"] = "0"
        return subprocess.run(
            ["/bin/sh", str(env_paths["script"])],
            env=env, capture_output=True, text=True, timeout=15,
        )

    def test_rendered_script_rc_and_c_static_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "g2sd_autoboot.sh"
            text = _render_script(script)
            r = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            for placeholder in ("@ROOT_UUID@", "@FIXTURE@", "@DEVICE@", "@BUILD@"):
                self.assertNotIn(placeholder, text)
            self.assertNotIn("kexec -p", text)
            self.assertNotIn("kexec -c", text)
            self.assertNotIn("--load-panic", text)
            self.assertNotIn("dji.media_player", text)
            self.assertNotIn("dji.gfsk_agent_service", text)
            self.assertNotIn("unmount emulated", text)

        rc_text = AUTOBOOT_RC.read_text(encoding="utf-8")
        self.assertIn("LD_PRELOAD /vendor/g2sd.so", rc_text)
        self.assertIn("G2_SD_AUTOBOOT 1", rc_text)
        self.assertIn("on property:dji.g2sd.boot=1", rc_text)

        src = AUTOBOOT_C.read_text(encoding="utf-8")
        self.assertGreaterEqual(int(re.search(r"#define\s+MAX_ENV\s+(\d+)", src).group(1)), 256)
        self.assertGreaterEqual(int(re.search(r"#define\s+MAX_ENVIRON\s+(\d+)", src).group(1)), 16384)
        self.assertLess(src.index("if (!marked)"), src.index("if (env_overflow"))
        self.assertIn("O_NOFOLLOW", src)
        self.assertIn("S_IFREG", src)
        self.assertIn("NR_fstat", src)

    def test_happy_path_unmounts_only_sdcard0_and_uses_g2_kexec_window(self) -> None:
        for style in ("early", "block"):
            with self.subTest(dev_style=style), tempfile.TemporaryDirectory() as td:
                ctx = self._setup_env(Path(td), dev_style=style)
                r = self._run(ctx)
                self.assertEqual(r.returncode, 0, r.stderr)
                calls = ctx["calls"].read_text()
                want_dev = "/dev/mmcblk1p2" if style == "early" else "/dev/block/mmcblk1p2"
                self.assertIn(f"mount -t ext4 -o ro,nosuid,nodev,noexec {ctx['root']}{want_dev}", calls)
                self.assertIn("test_hal_storage -c 0 volume unmount sdcard0", calls)
                self.assertNotIn("emulated", calls)
                self.assertIn("kexec -l", calls)
                self.assertIn("--mem-min=0x5000000 --mem-max=0x1dffffff", calls)
                self.assertIn("kexec -e", calls)
                cache = ctx["root"] / "cache/upgrade_test"
                self.assertEqual((cache / "UP_INFO_BLK_UP_TEST_SAVED_CMD").read_text(), PAYLOAD)
                self.assertEqual((cache / "upgrade_info").read_text(), EXPECTED_TAG)

    def test_foreign_block_and_tag_refused_and_off_marker_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(Path(td), foreign_block=b"echo foreign-ota")
            self._run(ctx)
            self.assertIn("foreign saved command pending", ctx["log"].read_text())
            self.assertEqual(
                (ctx["root"] / "cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD").read_bytes(),
                b"echo foreign-ota",
            )
            self.assertFalse(ctx["calls"].exists())

        foreign_tag = b"upgrade_tag:ota_pending\nvalue:0x1\n"
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(
                Path(td),
                foreign_block=PAYLOAD.encode("ascii"),
                foreign_tag=foreign_tag,
            )
            self._run(ctx)
            self.assertIn("foreign saved command pending", ctx["log"].read_text())
            self.assertEqual(
                (ctx["root"] / "cache/upgrade_test/upgrade_info").read_bytes(),
                foreign_tag,
            )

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

    def test_kill_switches_wrong_device_and_kexec_cleanup(self) -> None:
        cases = (
            ("disabled_card", {"disabled_card": True}, "disabled by card marker"),
            ("dryrun", {"dryrun_marker": True}, "dryrun marker present"),
            ("no_sd", {"sd_present": False}, "G2ROOT UUID not found"),
            ("bad_hash", {"bad_hash": True}, "payload hash mismatch"),
            ("busy_slot", {"kexec_loaded": "1"}, "normal kexec slot already busy"),
        )
        for label, kwargs, expected_msg in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                ctx = self._setup_env(Path(td), **kwargs)
                r = self._run(ctx)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(expected_msg, ctx["log"].read_text())
                calls = ctx["calls"].read_text() if ctx["calls"].exists() else ""
                self.assertNotIn("kexec -e", calls)

        for kwargs in ({"device": "e3t_zv300"}, {"build": "29024"}):
            with self.subTest(**kwargs), tempfile.TemporaryDirectory() as td:
                ctx = self._setup_env(Path(td), **kwargs)
                self._run(ctx)
                self.assertIn("unexpected stock device/build", ctx["log"].read_text())
                self.assertFalse(
                    (ctx["root"] / "cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD").exists()
                )

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup_env(Path(td), kexec_exec_rc=1)
            self._run(ctx)
            calls = ctx["calls"].read_text()
            self.assertIn("kexec -u", calls)
            self.assertIn("test_hal_storage -c 0 volume mount sdcard0", calls)
            self.assertIn("setprop dji.glasses_service=1", calls)
            self.assertNotIn("setprop dji.lte_service=\n", calls)


if __name__ == "__main__":
    unittest.main()
