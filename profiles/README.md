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

The two G3 profiles declare an optional `custom_os` overlay policy for flat
`/vendor` files (G3VENDOR) and the `/data` tree, with stock vendor `build.prop`
and `lib64/gps.default.so` hash-preserved. G3's generic custom-OS handoff hook
is opt-in via `--option custom_os_hook=1` or `--overlay`; see
[`docs/OVERLAY.md`](../docs/OVERLAY.md).

G2 has its own plugin/profile derived from our own hardware observations; the
current bench build `10.00.81.84` / `19109` validates stock files but refuses
to build until the production kernel/FDT pins are derived. G3 build `32055` has partial findings in OpenDJI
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
