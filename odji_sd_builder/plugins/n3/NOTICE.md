# N3 plugin attribution / third-party notices

The N3 kernel/DTB/config builder in this package is adapted from and builds on
the MIT-licensed Second Sight work by earlynerd and contributors:

- Project: [earlynerd/second-sight](https://github.com/earlynerd/second-sight)
- Copyright (c) 2026 Second Sight contributors
- License: MIT

The adapted pieces include `constants.py` (N3 layout/profile derivation),
`cold_state.py` + `cold_state_rules.json` + `cold_state_overrides.json`,
`kallsyms.py`, `fdt.py`, `kernel_build.py`, `zig_tools.py`, `asm/*.S`, and
portions of the N3 config/template helpers (`configs.py`, `templates/`,
`payload.py`). The N3 build 29024 layout values, symbol aliases, service
selection and cold-state overrides come from ODJI's N3 SD-card OS findings.

The N3 stock-menu ODJI selector (`templates/n3_odji_menu.c`) uses the
MIT-documented menu-injection shape from OpenDJI's `menu-inject` mod
(<https://github.com/LAP87/OpenDJI>, MIT); the implementation here is original
and freestanding. Its N3 0900 menu object-vtable GOT offsets and EW slot
layout are documented facts from that project. The full MIT license text is
reproduced in the repository root `THIRD_PARTY_NOTICES.md` and `LICENSE`.

The optional N3 runtime SELinux helper (`templates/n3_selinux_mod.c`,
`templates/n3_selinux_dmslice.c` and the card-first loader
`templates/n3_selinux_load.sh`) is based on the reviewed and merged OpenDJI
PR #92 (<https://github.com/LAP87/OpenDJI/pull/92>, MIT, Copyright (c) 2026
LAP87). The module and dm-linear helper are adapted from there; this builder's
host-only option emits them for the opt-in `runtime_selinux=1` path and uses
a read-only SD-card loader instead of the upstream inactive-vendor-slot write
and temporary TCP shell.

No DJI firmware, binaries, decompiled code, device serials or keys are stored
in this package. Stock system/vendor/rootfs/kernel/FDT inputs are supplied by
the user locally and verified against the loaded profile's pinned SHA-256
hashes.
