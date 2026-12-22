"""Host tests for the G2 stock-menu ODJI OS selector (preload, scripts, options)."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from odji_sd_builder.profile import load_profile
from odji_sd_builder.plugins.g2.payload import (
    resolve_g2_hooks,
    resolve_odji_menu_option,
)

REPO = Path(__file__).resolve().parents[1]
G2_DIR = REPO / "odji_sd_builder" / "plugins" / "g2"
TEMPLATES = G2_DIR / "templates"
MENU_C = TEMPLATES / "g2_odji_menu.c"
CUSTOM_OS_C = TEMPLATES / "g2_custom_os.c"
HANDOFF_SH = TEMPLATES / "g2_custom_os_handoff.sh"
SELECT_SH = TEMPLATES / "g2_odji_select.sh"
MENU_TEST_C = REPO / "tests" / "g2_odji_menu_test.c"
PROFILE = REPO / "profiles" / "g2-19109.json"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class G2OdjiMenuOptionTests(unittest.TestCase):
    def test_option_parsing_and_hook_autoresolution(self) -> None:
        profile = load_profile(PROFILE)
        self.assertFalse(resolve_odji_menu_option({}))
        self.assertTrue(resolve_odji_menu_option({"odji_menu": "1"}))
        self.assertTrue(resolve_odji_menu_option({"odji_menu": True}))
        self.assertFalse(resolve_odji_menu_option({"odji_menu": "0"}))
        for bad in ({"odji_menu": "maybe"}, {"odji_menu": 2}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_odji_menu_option(bad)

        hook, menu = resolve_g2_hooks({}, profile.data)
        self.assertIsNone(hook)
        self.assertFalse(menu)
        hook, menu = resolve_g2_hooks({"odji_menu": "1"}, profile.data)
        self.assertTrue(menu)
        self.assertIsNotNone(hook)
        self.assertEqual(hook["service"], "g2_custom_os")
        self.assertEqual(hook["preload"], "/vendor/g2_custom_os.so")
        self.assertEqual(hook["script"], "/data/g2/custom_os_handoff.sh")
        for bad in (
            {"odji_menu": "1", "custom_os_hook": "0"},
            {"odji_menu": "1", "custom_os": "0"},
            {"odji_menu": "1", "overlay": "0"},
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                resolve_g2_hooks(bad, profile.data)
        with self.assertRaises(ValueError):
            resolve_g2_hooks({"odji_menu": "maybe"}, profile.data)

    def test_menu_and_custom_os_preload_static_safety_contract(self) -> None:
        src = MENU_C.read_text(encoding="utf-8")
        for needle in (
            "@BUILD@",
            "G2_ODJI_MENU=1",
            'EXPECTED_DEVICE "e3t_zv900"',
            "MAX_ENVIRON 16384",
            "GOT_MAIN 0x4283108UL",
            "GOT_MORE 0x4285388UL",
            "DS_OFFSET (72 * 8)",
            "SLOT_RELOAD 52",
            "SLOT_DISMISS 54",
            "SLOT_POST 57",
            "libewrte_gfx_soft.11.00.so",
            "/data/g2/os.d",
            "/data/g2/custom_os.selection",
            "MAX_ENTRIES 8",
            "O_NOFOLLOW",
            "NR_fstat",
            "S_IFREG",
            "dlsym",
        ):
            self.assertIn(needle, src)
        # G2 menus use CoreOutline (+0xaa0), never CoreVerticalList_OnSetNoOfItems.
        import re as _re
        code_only = _re.sub(r"/\*.*?\*/", "", src, flags=_re.S)
        self.assertNotIn("CoreVerticalList_OnSetNoOfItems", code_only)
        self.assertNotIn("#include <stdio.h>", code_only)
        self.assertNotIn("pthread_create(", code_only)
        self.assertNotIn("system(", code_only)
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, src.lower())

        custom_src = CUSTOM_OS_C.read_text(encoding="utf-8")
        self.assertIn("G2_CUSTOM_OS=1", custom_src)
        self.assertIn("MAX_ENV 256", custom_src)
        self.assertIn("MAX_ENVIRON 16384", custom_src)
        self.assertLess(custom_src.index("if (!marked)"), custom_src.index("if (env_overflow"))
        self.assertIn("O_NOFOLLOW", custom_src)
        self.assertIn("S_IFREG", custom_src)
        self.assertIn("NR_fstat", custom_src)
        for token in ("tinkerglass", "raven"):
            self.assertNotIn(token, custom_src.lower())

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
            binary = Path(td) / "test_g2_odji_menu"
            proc = subprocess.run(
                [
                    cc, "-DG2_ODJI_MENU_TEST", '-DG2_ODJI_BUILD="19109"',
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


class G2OdjiMenuScriptTests(unittest.TestCase):
    def _setup(
        self,
        base: Path,
        selection: str | None = "stock",
        *,
        with_bootmode: bool = False,
        bootmode: str = "0",
        amt_state: str | None = None,
    ) -> dict[str, Path]:
        root = base / "root"
        bin_dir = base / "bin"
        (root / "data/g2/os.d").mkdir(parents=True)
        if with_bootmode:
            bm = root / "sys/devices/platform/soc/soc:bootmode/bootmode"
            bm.parent.mkdir(parents=True)
            bm.write_text(bootmode + "\n")
        if amt_state is not None:
            amt = root / "data/dji/amt/state"
            amt.parent.mkdir(parents=True)
            amt.write_text(amt_state + "\n")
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
            (root / "data/g2/custom_os.selection").write_text(selection + "\n")
        return {"root": root, "bin": bin_dir, "calls": calls}

    def _run_handoff(self, ctx: dict[str, Path]):
        env = os.environ.copy()
        env["G2ODJI_TEST_ROOT"] = str(ctx["root"])
        env["G2ODJI_TEST_PATH"] = f"{ctx['bin']}:/usr/bin:/bin"
        env["G2ODJI_SH"] = "/bin/sh"
        return subprocess.run(
            ["/bin/sh", str(HANDOFF_SH), "boot"],
            env=env, capture_output=True, text=True, timeout=15,
        )

    def _entry(self, ctx: dict[str, Path], name: str, body: str) -> Path:
        path = ctx["root"] / "data/g2/os.d" / name
        _write_exec(path, "#!/bin/sh\n" + body)
        return path

    def test_handoff_stock_kill_switches_and_missing_bootmode(self) -> None:
        cases = (
            ({"selection": "stock"}, "mode=boot selection=stock"),
            ({"selection": ""}, "mode=boot selection="),
            ({"selection": "none"}, "mode=boot selection=none"),
        )
        for kwargs, needle in cases:
            with self.subTest(**kwargs), tempfile.TemporaryDirectory() as td:
                ctx = self._setup(Path(td), **kwargs)
                r = self._run_handoff(ctx)
                self.assertEqual(r.returncode, 0, r.stderr)
                log = (ctx["root"] / "data/g2/custom_os_handoff.log").read_text()
                self.assertIn(needle, log)
                self.assertNotIn("starting custom OS", log)

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha")
            (ctx["root"] / "data/g2/DISABLED").write_text("")
            self._entry(ctx, "alpha.sh", "exit 0\n")
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn(
                "disabled; staying stock",
                (ctx["root"] / "data/g2/custom_os_handoff.log").read_text(),
            )

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha", with_bootmode=True, bootmode="1")
            self._entry(ctx, "alpha.sh", "exit 0\n")
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn(
                "charger bootmode",
                (ctx["root"] / "data/g2/custom_os_handoff.log").read_text(),
            )

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha", amt_state="aging_test")
            self._entry(ctx, "alpha.sh", "exit 0\n")
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn(
                "aging mode (aging_test)",
                (ctx["root"] / "data/g2/custom_os_handoff.log").read_text(),
            )

    def test_handoff_dispatches_valid_entry_and_restores_on_failure(self) -> None:
        # Missing bootmode node (G2 stock 19109) proceeds cleanly to dispatch.
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._setup(base, selection="alpha", with_bootmode=False)
            marker = base / "entry-ran"
            self._entry(ctx, "alpha.sh", f'[ "$1" = start ] || exit 9\necho "$1" > "{marker}"\n')
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(marker.read_text().strip(), "start")
            log = (ctx["root"] / "data/g2/custom_os_handoff.log").read_text()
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

        for selection, needle in (
            ("../escape", "invalid selection"),
            ("a b", "invalid selection"),
            ("missing", "entry missing"),
        ):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as td:
                ctx = self._setup(Path(td), selection=selection)
                r = self._run_handoff(ctx)
                self.assertEqual(r.returncode, 0)
                self.assertIn(needle, (ctx["root"] / "data/g2/custom_os_handoff.log").read_text())

        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection="alpha")
            target = ctx["root"] / "data/g2/os.d" / "real.sh"
            _write_exec(target, "#!/bin/sh\nexit 0\n")
            (ctx["root"] / "data/g2/os.d" / "alpha.sh").symlink_to(target)
            r = self._run_handoff(ctx)
            self.assertEqual(r.returncode, 0)
            self.assertIn(
                "entry alpha missing",
                (ctx["root"] / "data/g2/custom_os_handoff.log").read_text(),
            )

    def test_select_helper_writes_selection_and_optional_reboot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctx = self._setup(Path(td), selection=None)
            env = os.environ.copy()
            env["G2ODJI_TEST_ROOT"] = str(ctx["root"])
            env["G2ODJI_TEST_PATH"] = f"{ctx['bin']}:/usr/bin:/bin"
            r = subprocess.run(
                ["/bin/sh", str(SELECT_SH), "alpha-1", "reboot"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(
                (ctx["root"] / "data/g2/custom_os.selection").read_text(), "alpha-1\n"
            )
            self.assertIn("reboot", ctx["calls"].read_text())

            r = subprocess.run(
                ["/bin/sh", str(SELECT_SH), "../bad"],
                env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(
                (ctx["root"] / "data/g2/custom_os.selection").read_text(), "alpha-1\n"
            )


if __name__ == "__main__":
    unittest.main()
