# Profiles

Profiles are declarative, fail-closed per-firmware build pins. They contain
metadata, stock file hashes, layout/requirements and references to findings;
they never contain firmware files, binaries, serial numbers or keys.

## Status

| Profile | Family | Device | Firmware | Build | Status |
|---|---|---|---|---|---|
| `g3-35808.json` | G3 | `e3t_zv902` | `01.00.1500` | `35808` | Ready (second-sight MIT reference) |
| `g3-38460.json` | G3 | `e3t_zv902` | `01.00.1600` | `38460` | Ready (second-sight MIT reference) |
| `n3-29024.json` | N3 | `e3t_zv300` | `01.00.0900` | `29024` | Ready (ODJI N3 findings) |
| `g2-19109.json` | G2 | `e3t_zv900` | `01.12.0000` | `19109` | Partial scaffold (stock validation only; kernel/FDT pins missing) |

The `n3-29024.json`, `g3-35808.json` and `g3-38460.json` profiles declare an
optional `custom_os` overlay policy for flat `/vendor` files (`N3VENDOR` /
`G3VENDOR`) and the `/data` tree. Stock vendor `build.prop` and
`lib64/gps.default.so` are hash-preserved on all three, and N3 also preserves
`default.prop`. Both N3 and G3 generic custom-OS handoff hooks are opt-in via
`--option custom_os_hook=1` or `--overlay`; see
[`docs/OVERLAY.md`](../docs/OVERLAY.md).

G2 has its own plugin/profile derived from our own hardware observations; the
current bench build `10.00.81.84` / `19109` now carries live-verified Linux
`4.9.130` kernel/kallsyms/FDT/rootfs pins, `boot_modules` and a declarative
`custom_os` policy (preserving `build.prop`, `default.prop` and
`lib64/libpwirispq.so`), while remaining `partial` until early `.init` capture
and G2 4.9 boot transforms are implemented. G3 build `32055` has partial findings in OpenDJI
(`docs/g3-build-support-requirements.md`) but is not a complete ready profile
yet. Integra, Goggles V2 and first-generation Goggles are not started because
we do not currently have hardware access for validation.

## Adding a profile

1. Copy an existing profile and change identity fields.
2. Include all required stock hashes/pins from the target build; never guess
   hashes or reuse a neighboring build's build-specific values.
3. Mark `status` as `partial` until every field needed by the plugin is
   verified on hardware; only then set `ready`.
4. Keep source references/attribution (e.g. earlynerd/second-sight, OpenDJI
   findings) in `source`/`references`.
