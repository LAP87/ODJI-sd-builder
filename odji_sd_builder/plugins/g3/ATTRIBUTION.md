# Attribution — Goggles 3 plugin

The G3 builder in this directory is adapted from **Second Sight**:

- Project: [earlynerd/second-sight](https://github.com/earlynerd/second-sight)
- License: MIT
- Copyright: Copyright (c) 2026 Second Sight contributors

Adapted source modules include the plugin core (`constants.py`, `kallsyms.py`,
`cold_state.py`, `cold_state_rules.json`, `fdt.py`, `kernel_build.py`,
`initramfs.py`, `splash.py`, `zig_tools.py`, `extract.py`, `capture_init.py`,
`provision.py`, `launcher.py`, `autoboot.py`, `adb_watch.py`, `cli.py`), the
ARM64 assembly shims under `asm/`, the C helpers under `c/` (including the
clean-room `custom_os.c` preload template), the scripts under `scripts/`, and
the generic custom-OS hook resolver in `custom_os.py`. Each adapted file
carries an SPDX MIT header and copyright notice.

The full MIT license text is reproduced in the repository's
[`THIRD_PARTY_NOTICES.md`](../../../THIRD_PARTY_NOTICES.md) (section “Second
Sight”). This plugin contains no DJI firmware, binaries, dumps, keys or
serials. The second-sight bundled splash PNG is not copied; `splash.py` omits
it and uses a code-generated default unless a user supplies a splash or an
own/MIT asset.

Per-build verification pins are read from the repository profiles
`profiles/g3-35808.json` and `profiles/g3-38460.json`.
