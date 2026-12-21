"""Host tests for the N3 stock-menu ODJI OS selector (preload, scripts, options)."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from elftools.elf.elffile import ELFFile

from odji_sd_builder.profile import load_profile
from odji_sd_builder.plugins.n3 import configs
from odji_sd_builder.plugins.n3.payload import (
    resolve_n3_hooks,
    resolve_odji_menu_option,
)

REPO = Path(__file__).resolve().parents[1]
N3_DIR = REPO / "odji_sd_builder" / "plugins" / "n3"
TEMPLATES = N3_DIR / "templates"
MENU_C = TEMPLATES / "n3_odji_menu.c"
HANDOFF_SH = TEMPLATES / "n3_custom_os_handoff.sh"
SELECT_SH = TEMPLATES / "n3_odji_select.sh"
MENU_TEST_C = REPO / "tests" / "n3_odji_menu_test.c"
PROFILE = REPO / "profiles" / "n3-29024.json"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class N3OdjiMenuOptionTests(unittest.TestCase):
    def test_option_parsing_and_hook_autoresolution(self) -> None:
        profile = load_profile(PROFILE)
        self.assertFalse(resolve_odji_menu_option({}))
        self.assertTrue(resolve_odji_menu_option({"odji_menu": "1"}))
        self.assertTrue(resolve_odji_menu_option({"odji_menu": True}))
        self.assertFalse(resolve_odji_menu_option({"odji_menu": "0"}))
        for bad in ({"odji_menu": "maybe"}, {"odji_menu": 2}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_odji_menu_option(bad)

        hook, menu = resolve_n3_hooks({}, profile.data)
        self.assertIsNone(hook)
        self.assertFalse(menu)
        hook, menu = resolve_n3_hooks({"odji_menu": "1"}, profile.data)
        self.assertTrue(menu)
        self.assertIsNotNone(hook)
        self.assertEqual(hook["service"], "n3_custom_os")
        self.assertEqual(hook["preload"], "/vendor/n3_custom_os.so")
        for bad in (
            {"odji_menu": "1", "custom_os_hook": "0"},
            {"odji_menu": "1", "custom_os": "0"},
            {"odji_menu": "1", "overlay": "0"},
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_n3_hooks(bad, profile.data)
        with self.assertRaises(ValueError):
            resolve_n3_hooks({"odji_menu": "maybe"}, profile.data)

    def test_menu_preload_static_safety_contract(self) -> None:
        src = MENU_C.read_text(encoding="utf-8")
        self.assertIn("@BUILD@", src)
        self.assertIn("N3_ODJI_MENU=1", src)
        self.assertIn("ro.build.version.incremental=", src)
        self.assertIn("GOT_MAIN 0x6316bf0UL", src)
        self.assertNotIn("GOT_MORE", src)
        self.assertIn("MxBindableAbstractMenu_AddItemFromData", src)
        self.assertIn("EwNewStringAnsi", src)
        self.assertIn("EwPostSignal", src)
        self.assertIn("deferred_switch", src)
        self.assertIn("zero_count", src)
        self.assertNotIn("wrap_size", src)
        self.assertNotIn("wrap_at", src)
        self.assertIn("#define O_DIRECTORY 040000L", src)
        self.assertIn("#define O_NOFOLLOW 0100000L", src)
        self.assertIn("/data/n3/os.d", src)
        self.assertIn("/data/n3/custom_os.selection", src)
        self.assertIn("MAX_ENTRIES 8", src)
        self.assertIn("BEEPS_OFF_PATH", src)
        for sym in ("buzzer_play", "buzzer_stop", "gs_buzzer_playback"):
            self.assertIn(sym, src)
        self.assertIn("dlsym", src)
        self.assertNotIn("#include <stdio.h>", src)
        self.assertNotIn("pthread_create(", src)
        self.assertNotIn("system(", src)
        lower = src.lower()
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, lower)
        self.assertIn("sync", SELECT_SH.read_text(encoding="utf-8"))
        for script in (HANDOFF_SH, SELECT_SH):
            text = script.read_text(encoding="utf-8")
            self.assertNotIn("tinkerglass", text.lower())
            self.assertNotIn("raven", text.lower())
            check = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_menu_c_host_test(self) -> None:
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            self.skipTest("host C compiler not available")
        with tempfile.TemporaryDirectory() as td:
            binary = Path(td) / "test_n3_odji_menu"
            proc = subprocess.run(
                [
                    cc, "-DN3_ODJI_MENU_TEST", '-DN3_ODJI_BUILD="29024"',
                    "-Wall", "-Wextra", "-Werror", "-O2",
                    "-o", str(binary), str(MENU_C), str(MENU_TEST_C), "-ldl",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("OK", run.stdout)


class N3OdjiMenuScriptTests(unittest.TestCase):
    def _setup(self, base: Path, selection: str | None = "stock") -> dict[str, Path]:
        root = base / "root"
        bin_dir = base / "bin"
        (root / "data/n3/os.d").mkdir(parents=True)
        (root / "sys/devices/platform/soc/soc:bootmode").mkdir(parents=True)
        (root / "sys/devices/platform/soc/soc:bootmode/bootmode").write_text("0\n")
        bin_dir.mkdir()
        calls = base / "calls.log"
        _write_exec(
            bin_dir / "setprop",
            f'#!/bin/sh\necho "setprop $1=$2" >> "{calls}"\n',
        )
        _write_exec(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
        _write_exec(
            bin_dir / "reboot",
            f'#!/bin/sh\necho "reboot" >> "{calls}"\n',
        )
        if selection is not None:
            (root / "data/n3/custom_os.selection").write_text(selection + "\n")
        return {"root": root, "bin": bin_dir, "calls": calls}

    def _run_handoff(self, ctx: dict[str, Path], env_extra: dict[str, str] | None = None):
        env = os.environ.copy()
        env["N3ODJI_TEST_ROOT"] = str(ctx["root"])
        env["N3ODJI_TEST_PATH"] = f"{ctx['bin']}:/usr/bin:/bin"
        env["N3ODJI_SH"] = "/bin/sh"
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            ["/bin/sh", str(HANDOFF_SH), "boot"],
            env=env, capture_output=True, text=True, timeout=15,
        )

    def _entry(self, ctx: dict[str, Path], name: str, body: str) -> Path:
        path = ctx["root"] / "data/n3/os.d" / name
        _write_exec(path, "#!/bin/sh\n" + body)
        return path

    def test_handoff_stock_and_kill_switches(self) -> None:
        cases = (
            ({"selection": "stock"}, "mode=boot selection=stock"),
            ({"selection": ""}, "mode=boot selection="),
            ({"selection": "none"}, "mode=boot selection=none"),
        )
        for kwargs, needle in cases:
            with self.subTest(**kwargs), tempfile.TemporaryDirectory() as td:
                ctx = self._setup(Path(td), **kwargs)
                self._entry(ctx, "alpha.sh", "echo started > /tmp/should-not-run\n")
                r = self._run_handoff(ctx)
                self.assertEqual(r.returncode, 0, r.stderr)
                log = (ctx["root"] / "data/n3/custom_os_handoff.log").read_text()
                self.assertIn(needle, log)
                self.assertNotIn("starting custom OS", log)
                self.assertFalse(ctx["calls"].exists())

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha")
            (ctx["root"] / "data/n3/DISABLED").write_text("")
            self._entry(ctx, "alpha.sh", "exit 0\n")
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn("disabled; staying stock",
                          (ctx["root"] / "data/n3/custom_os_handoff.log").read_text())

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha")
            (ctx["root"] / "sys/devices/platform/soc/soc:bootmode/bootmode").write_text("1\n")
            self._entry(ctx, "alpha.sh", "exit 0\n")
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn("charger bootmode",
                          (ctx["root"] / "data/n3/custom_os_handoff.log").read_text())

    def test_handoff_dispatches_valid_entry_and_restores_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base, selection="alpha")
            marker = base / "entry-ran"
            self._entry(ctx, "alpha.sh", f'[ "$1" = start ] || exit 9\necho "$1" > "{marker}"\n')
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(marker.read_text().strip(), "start")
            log = (ctx["root"] / "data/n3/custom_os_handoff.log").read_text()
            self.assertIn("starting custom OS alpha", log)
            self.assertIn("custom OS alpha started", log)

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="bad")
            self._entry(ctx, "bad.sh", "exit 7\n")
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 7)
            calls = ctx["calls"].read_text()
            self.assertIn("setprop dji.glasses_service=0", calls)
            self.assertIn("setprop dji.glasses_service=1", calls)
            log = (ctx["root"] / "data/n3/custom_os_handoff.log").read_text()
            self.assertIn("failed rc=7", log)

        for selection, needle in (
            ("../escape", "invalid selection"),
            ("a b", "invalid selection"),
            ("missing", "entry missing"),
        ):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as td:
                ctx = self._setup(Path(td), selection=selection)
                r = self._run_handoff(ctx)
                self.assertEqual(r.returncode, 0)
                self.assertIn(needle,
                              (ctx["root"] / "data/n3/custom_os_handoff.log").read_text())
                self.assertFalse(ctx["calls"].exists())

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha")
            target = ctx["root"] / "data/n3/os.d" / "real.sh"
            _write_exec(target, "#!/bin/sh\nexit 0\n")
            (ctx["root"] / "data/n3/os.d" / "alpha.sh").symlink_to(target)
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn("entry alpha missing",
                          (ctx["root"] / "data/n3/custom_os_handoff.log").read_text())

    def test_select_helper_writes_selection_and_optional_reboot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection=None)
            root, bin_dir, calls = ctx["root"], ctx["bin"], ctx["calls"]
            env = os.environ.copy()
            env["N3ODJI_TEST_ROOT"] = str(root)
            env["N3ODJI_TEST_PATH"] = f"{bin_dir}:/usr/bin:/bin"
            r = subprocess.run(
                ["/bin/sh", str(SELECT_SH), "alpha-1", "reboot"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(
                (root / "data/n3/custom_os.selection").read_text(), "alpha-1\n"
            )
            self.assertIn("reboot", calls.read_text())

            r = subprocess.run(
                ["/bin/sh", str(SELECT_SH), "../bad"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(
                (root / "data/n3/custom_os.selection").read_text(), "alpha-1\n"
            )


ENV_STOCK = os.environ.get("ODJI_N3_STOCK_DIR")
ENV_ZIG = os.environ.get("ODJI_ZIG")
HAVE_BUILD_INPUTS = bool(
    ENV_STOCK and ENV_ZIG and Path(ENV_STOCK).is_dir() and Path(ENV_ZIG).is_file()
)


@unittest.skipUnless(
    HAVE_BUILD_INPUTS,
    "set ODJI_N3_STOCK_DIR and ODJI_ZIG to run N3 odji_menu build integration test",
)
class N3LocalOdjiMenuBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="odji-n3-menu-test-"))
        cls.out = cls.tmp / "out"
        cls.work = cls.tmp / "work"
        cls.proc = subprocess.run(
            [
                sys.executable, "-m", "odji_sd_builder.cli", "build",
                "--profile", "n3-29024",
                "--stock", ENV_STOCK,
                "--out", str(cls.out),
                "--work", str(cls.work),
                "--root-uuid", "b56472c3-6916-4d3f-9ad2-ddffd241993b",
                "--zig", ENV_ZIG,
                "--option", "verify_parity=0",
                "--option", "odji_menu=1",
                "--json",
            ],
            cwd=REPO, capture_output=True, text=True, timeout=300,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_odji_menu_build_outputs_and_sdsvc_contract(self) -> None:
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        so_path = self.out / "n3_odji_menu.so"
        handoff = self.out / "odji_menu" / "custom_os_handoff.sh"
        select = self.out / "odji_menu" / "odji_select.sh"
        for path in (so_path, handoff, select):
            self.assertTrue(path.is_file(), str(path))
        self.assertEqual(so_path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(handoff.stat().st_mode & 0o777, 0o755)
        self.assertEqual(select.stat().st_mode & 0o777, 0o755)
        with so_path.open("rb") as handle:
            elf = ELFFile(handle)
            self.assertEqual(elf.header["e_machine"], "EM_AARCH64")
            self.assertEqual(elf.header["e_type"], "ET_DYN")
            self.assertGreater(elf.get_section_by_name(".init_array")["sh_size"], 0)
            dynsym = elf.get_section_by_name(".dynsym")
            imports = sorted(
                sym.name for sym in dynsym.iter_symbols()
                if sym.name and sym["st_shndx"] == "SHN_UNDEF"
            )
            self.assertEqual(imports, ["dlopen", "dlsym"])
            for seg in elf.iter_segments():
                if seg["p_type"] == "PT_LOAD":
                    self.assertNotEqual(seg["p_flags"] & 0x3, 0x3)

        sdsvc = (self.out / "configs" / "sdsvc.x").read_bytes()
        sections = configs.read_sections(sdsvc)
        glasses = sections["service dji_glasses /system/bin/dji_glasses -g -f"]
        self.assertIn("setenv LD_PRELOAD /vendor/n3_odji_menu.so", glasses)
        self.assertIn("setenv N3_ODJI_MENU 1", glasses)
        self.assertIn("service n3_custom_os /system/bin/dji_glasses", sections)
        self.assertEqual(
            sections["on sd_os_handoff"],
            ["setprop sys.n3_sd_os.handoff_ready 1", "start n3_custom_os"],
        )
        lower = sdsvc.decode("utf-8").lower()
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, lower)

        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["odji_menu"]["preload"], "/vendor/n3_odji_menu.so")
        self.assertEqual(manifest["odji_menu"]["preload_output"], "n3_odji_menu.so")
        self.assertEqual(manifest["odji_menu"]["build"], "29024")
        self.assertEqual(
            manifest["odji_menu"]["preload_sha256"],
            __import__("hashlib").sha256(so_path.read_bytes()).hexdigest(),
        )
        checksums = (self.out / "checksums.sha256").read_text(encoding="utf-8")
        for name in (
            "n3_odji_menu.so", "odji_menu/custom_os_handoff.sh",
            "odji_menu/odji_select.sh",
        ):
            self.assertIn(name, checksums)
        result = json.loads(self.proc.stdout)
        for name in (
            "n3_odji_menu.so", "odji_menu/custom_os_handoff.sh",
            "odji_menu/odji_select.sh",
        ):
            self.assertIn(name, result["files"])


if __name__ == "__main__":
    unittest.main()
