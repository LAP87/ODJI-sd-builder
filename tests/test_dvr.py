"""Host-only tests for the DVR helper controller and C on-device tools."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from odji_sd_builder import dvr

REPO = Path(__file__).resolve().parents[1]


class DvrParserTests(unittest.TestCase):
    def test_parse_final_path_and_status(self) -> None:
        out = (
            "[12:00:00.000] media_recorder_start(id=0) -> 0\n"
            "[12:00:00.100] recording id=0 path=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MOV\n"
            "[12:00:03.100] idle id=0 final_path=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MOV\n"
        )
        self.assertEqual(dvr.parse_final_path(out), "/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MOV")
        status = dvr.parse_status(
            "id=0 state=3(recording) dev=0 file_type=0 res=1920x1080 "
            "fps=30000/1000 path=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MOV\n"
        )
        self.assertEqual(status["state"], 3)
        self.assertEqual(status["state_name"], "recording")
        self.assertEqual(status["path"], "/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0001.MOV")
        self.assertEqual(status["fps"], "30000/1000")

    def test_build_helper_command_validation(self) -> None:
        cmd = dvr.build_helper_command(
            Path("/data/local/tmp/odji-dvrctl"), "record", seconds=2.5, fps="60000/1001", record_id=0
        )
        self.assertEqual(
            cmd,
            ["/data/local/tmp/odji-dvrctl", "record", "--seconds", "2.5", "--fps", "60000/1001"],
        )
        with self.assertRaises(ValueError):
            dvr.build_helper_command(Path("x"), "record")
        with self.assertRaises(ValueError):
            dvr.build_helper_command(Path("x"), "bogus")

    def test_missing_helper_fails_clearly(self) -> None:
        with self.assertRaises(dvr.DvrError):
            dvr.find_helper("/nonexistent/odji-dvrctl")

    def test_resolve_remote_helper(self) -> None:
        self.assertEqual(dvr.resolve_remote_helper(), "/data/local/tmp/odji-dvrctl")
        self.assertEqual(
            dvr.resolve_remote_helper("/data/local/odji-dvrctl"),
            "/data/local/odji-dvrctl",
        )
        old = os.environ.get("ODJI_DVR_REMOTE_HELPER")
        try:
            os.environ["ODJI_DVR_REMOTE_HELPER"] = "/data/dji/odji-dvrctl"
            self.assertEqual(dvr.resolve_remote_helper(), "/data/dji/odji-dvrctl")
            self.assertEqual(
                dvr.resolve_remote_helper("/data/local/odji-dvrctl"),
                "/data/local/odji-dvrctl",
            )
        finally:
            if old is None:
                os.environ.pop("ODJI_DVR_REMOTE_HELPER", None)
            else:
                os.environ["ODJI_DVR_REMOTE_HELPER"] = old
        for bad in ("", "relative/odji-dvrctl", "/data/../odji-dvrctl", "/data/a b", "/data\nodji"):
            with self.subTest(path=bad):
                with self.assertRaises(ValueError):
                    dvr.resolve_remote_helper(bad)


class _FakeProc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _FakeRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.pull: list[str] = []

    def __call__(self, args, *, check=False):
        args = list(args)
        self.calls.append(args)
        if args[0] == "push":
            return _FakeProc(0)
        if args[0] == "shell" and args[1].startswith("chmod"):
            return _FakeProc(0)
        if args[0] == "shell":
            return _FakeProc(
                0,
                "[12:00:00] recording id=0 path=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0009.MOV\n"
                "[12:00:02] idle id=0 final_path=/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0009.MOV\n",
            )
        if args[0] == "pull":
            self.pull.append(args[1])
            Path(args[2]).write_bytes(b"fake-mp4")
            return _FakeProc(0)
        return _FakeProc(1, stderr="unexpected")


class DvrRunTests(unittest.TestCase):
    def test_record_with_fake_runner_and_pull(self) -> None:
        helper = Path(self.id().replace(".", "_"))
        # find_helper needs an existing file; use a temp file via helper=temp path.
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp) / "odji-dvrctl"
            h.write_bytes(b"fake")
            out_dir = Path(tmp) / "clips"
            runner = _FakeRunner()
            result = dvr.run_dvr(
                "record", serial="N3SDADB", helper=h, seconds=2,
                pull_dir=out_dir, runner=runner,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["path"], "/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_0009.MOV")
            self.assertTrue(Path(result["pulled"]).is_file())
            self.assertTrue(any(c[0] == "push" for c in runner.calls))
            self.assertTrue(any(c[0] == "pull" for c in runner.calls))
            del helper

    def test_record_custom_remote_helper(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            h = Path(tmp) / "odji-dvrctl"
            h.write_bytes(b"fake")
            runner = _FakeRunner()
            result = dvr.run_dvr(
                "status", serial="G2SERIAL", helper=h,
                remote_helper="/data/local/odji-dvrctl", runner=runner,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["remote_helper"], "/data/local/odji-dvrctl")
            push = next(c for c in runner.calls if c[0] == "push")
            self.assertEqual(push[1:], [str(h), "/data/local/odji-dvrctl"])
            chmod = next(c for c in runner.calls if c[0] == "shell" and c[1].startswith("chmod"))
            self.assertIn("/data/local/odji-dvrctl", chmod[1])
            self.assertTrue(result["command"].startswith("/data/local/odji-dvrctl "))

            class _FailPush(_FakeRunner):
                def __call__(self, args, *, check=False):
                    args = list(args)
                    self.calls.append(args)
                    if args[0] == "push":
                        return _FakeProc(1, stderr="Read-only file system")
                    return _FakeProc(0, "recording id=0 path=/mnt/media_rw/sdcard0/x.mov\n")

            with self.assertRaises(dvr.DvrError) as ctx:
                dvr.run_dvr(
                    "status", serial="G2SERIAL", helper=h,
                    remote_helper="/data/local/tmp/odji-dvrctl", runner=_FailPush(),
                )
            self.assertIn("/data/local/tmp/odji-dvrctl", str(ctx.exception))


class DvrHostCompileTests(unittest.TestCase):
    def test_host_mock_suite(self) -> None:
        sh = shutil.which("sh")
        cc = shutil.which("cc") or shutil.which("gcc")
        if not sh or not cc:
            self.skipTest("POSIX shell/cc not available")
        proc = subprocess.run(
            [sh, "tools/dvr/tests/run_host_test.sh"], cwd=REPO,
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("HOST TESTS PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
