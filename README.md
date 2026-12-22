# ODJI SD Builder

An independent, MIT-licensed, firmware- and goggle-agnostic SD-card OS builder
for DJI goggles. It is designed to be reusable by any project, not tied to
Tinkerglass or a single goggle model.

**No proprietary binaries, firmware dumps, device serials or keys are
distributed in this repository.** The builder consumes stock artifacts from the
owner's own device/dump locally and emits an SD-card payload/image locally.
Firmware-specific knowledge lives in declarative profiles and/or OpenDJI
findings, not as bundled vendor code.

This is an independent research/interoperability tool, not affiliated with,
endorsed by, or supported by DJI. Use on your own hardware at your own risk.

## Design

- **Core (`odji_sd_builder/core/`)** — goggle/firmware-neutral engine:
  profile loading/validation, stock-artifact verification, partition and FDT
  handling, initramfs/payload assembly, image build and checksums.
- **Plugins (`odji_sd_builder/plugins/<family>/`)** — per-family behavior that
  cannot be expressed in a declarative profile (boot capture/provisioning,
  device-specific transforms, kernel patch adapters). Initial plugins:
  - `g3` — Goggles 3, based on the MIT-licensed
    [earlynerd/second-sight](https://github.com/earlynerd/second-sight) work
    and build pins.
  - `n3` — Goggles N3, based on ODJI's N3 SD-card OS findings.
  - `g2` — Goggles 2 (`e3t_zv900`, build `19109` / `10.00.81.84`), partial
    plugin with verified stock validation, Linux `4.9.130` kallsyms decoder,
    FDT transform builder (disabling `dwmmc0`, keeping `dwsd0` and Wi-Fi
    `dwsdio` enabled), dual-volume storage/fstab generators, `plan` option
    parity (`selinux`, `custom_os_hook`, `odji_menu`, `autoboot`, `--overlay`),
    and a host-side companion-artifact builder; full SD-OS kernel `build`
    remains refused until pre-`free_initmem()` `.init` capture and Linux 4.9
    cold-state kernel patching exist.
- **Profiles (`profiles/*.json`)** — declarative, fail-closed per-firmware
  build pins: identity, kernel release, stock file hashes, partition/layout
  and device quirks. A profile is only usable when every required pin is
  present; unknown builds fail closed.

Other families (Integra, Goggles V2, first-generation Goggles) are not started
because we do not currently have hardware access to derive and validate them.

## Current profile status

| Profile | Device | Firmware | Build | Status |
|---|---|---|---|---|
| `g3-35808` | Goggles 3 (`e3t_zv902`) | `01.00.1500` | `35808` | Ready (reference: second-sight MIT) |
| `g3-38460` | Goggles 3 (`e3t_zv902`) | `01.00.1600` | `38460` | Ready (reference: second-sight MIT) |
| `n3-29024` | Goggles N3 (`e3t_zv300`) | `01.00.0900` | `29024` | Ready (ODJI findings) |
| `g2-19109` | Goggles 2 (`e3t_zv900`) | `01.12.0000` | `19109` | Partial (4.9 kallsyms, FDT, dual-volume configs, companion artifacts ready; full build refused) |

See [`profiles/README.md`](profiles/README.md) for the schema and contribution
rules.

## Verification status

- **G3 38460 profile (`01.00.1600`, build `38460`):** all pins were verified against live-extracted 38460 stock artifacts (including the pre-free `kernel_init.bin`); `validate-stock`, `plan`, the default `build`, and the opt-in `custom_os_hook=1` build pass at `9926392` (`90` tests).
- **Live 38460 SD-card OS:** on 2026-12-20 a G3 build 38460 booted a second-sight-provisioned SD OS (`G3SDADB`, `G3ROOT`/`G3VENDOR`/`G3VIDEO` mounts, internal eMMC disabled, stock services running, card-present autoboot installed). That live boot used the second-sight flow, not a hook-enabled `ODJI SD Builder` custom-OS overlay.
- **G3 custom-OS hook:** the clean-room `g3_custom_os` hook is opt-in and build/test-validated only; a live hook boot with the overlay-provided preload/handoff script remains an open validation step. See [`docs/OVERLAY.md`](docs/OVERLAY.md) for the card/overlay contract.
- **N3 runtime SELinux option (`runtime_selinux=1`):** live-verified on 2026-12-22 on N3 fw `01.00.0900` (build `29024`) SD OS (`N3SDADB`): card-hosted `system_file`-labelled modules switched Permissive ↔ Enforcing via the loader run from `dji_services`, while a `system_data_file`-labelled control module was rejected under Enforcing. Also live-verified on a stock eMMC boot (Enforcing) using the card N3ROOT UUID-mount fallback, with the card `DISABLED` marker and SD-OS autoboot trigger used to return to SD OS. See [`docs/OVERLAY.md`](docs/OVERLAY.md).

## Quick start

Requires Python 3.12+ (`pip install -e .` or run from the checkout). Building a
payload also needs the stock artifacts for that profile and a Zig 0.15.2+
compiler; no firmware is distributed here.

```sh
python3 -m odji_sd_builder.cli doctor
python3 -m odji_sd_builder.cli list-profiles
python3 -m odji_sd_builder.cli list-plugins
python3 -m odji_sd_builder.cli show-profile n3-29024
python3 -m odji_sd_builder.cli validate-profile profiles/g3-35808.json
python3 -m odji_sd_builder.cli validate-stock --profile n3-29024 --stock <stock-dir>
python3 -m odji_sd_builder.cli plan --profile n3-29024 --stock <stock-dir> --out <out-dir>
python3 -m odji_sd_builder.cli build --profile n3-29024 --stock <stock-dir> --out <out-dir> --zig <zig>
```

N3 SD payloads default to SELinux **Permissive** for modding/developer access
(eMMC stays disabled and `/system` is never touched); add
`--option selinux=enforcing` for a stock-parity release payload. See
[`docs/OVERLAY.md`](docs/OVERLAY.md).

### N3 build options

N3 bootargs are always emitted in the clean set: no `initcall_debug`, no broad
`lsm=` list, and no device identifiers (`chip_sn`, `board_sn`, `production_sn`,
`wifi_key`); `security=selinux` and the selected SELinux mode remain. Nothing
needs to be sanitized after the build.

Additional `--option KEY=VALUE` flag for `n3-29024`:

- `--option autoboot=1`: in addition to the payload, emit a persistent
  auto-boot bundle under `out/autoboot/`:
  - `n3sd.so` → flat `/vendor/n3sd.so` (preload for the stock
    `dji_glasses` carrier service)
  - `n3sd_boot.rc` → flat `/vendor/n3sd_boot.rc` (loaded from RAM by
    `ctl.loadrc`)
  - `n3sd_autoboot.sh` → flat `/vendor/n3sd_autoboot.sh` (waits for stock
    userspace to settle, verifies the card payload, stops stock clients,
    unmounts `sdcard0`, does one-shot `kexec -c -e`, re-arms the trigger)
  - `trigger/upgrade_info` and `trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD` →
    `/cache/upgrade_test/` saved-command trigger
  The option is off by default and never changes `/vendor/default.prop` or
  `/system`; the generated manifest records the exact files and trigger
  command. The bundle is host output only (it is not written to a device by
  `build`).
- `--option odji_menu=1`: emit the stock-SD-OS-only ODJI OS selector
  (`n3_odji_menu.so`) plus `odji_menu/custom_os_handoff.sh` and
  `odji_menu/odji_select.sh`. The preload is added only to the stock
  `dji_glasses` service (`LD_PRELOAD=/vendor/n3_odji_menu.so`) and adds one
  `ODJI` row to the stock main sidebar; that row opens an ODJI page with
  `Back`, `Stock`, and one row per loadable `/data/n3/os.d/<id>.sh` entry. A
  custom OS (Tinkerglass, Raven or any other entry) is a separate UI and never
  gets the ODJI menu; it can return to the stock SD OS by writing `stock` to
  `/data/n3/custom_os.selection` and rebooting (for example with
  `odji_select.sh stock reboot`). The option auto-enables the generic
  custom-OS handoff hook unless it was explicitly disabled; see
  [`docs/OVERLAY.md`](docs/OVERLAY.md).
- `--option runtime_selinux=1`: **opt-in, host-only** N3 runtime SELinux helper
  bundle (`runtime_selinux/`): permissive/enforcing kernel modules, the
  `n3_selinux_dmslice` dm-linear helper, a 4 MiB labelled ext4 image and a
  card-first `n3_selinux_load.sh` loader. The merged OpenDJI PR #92 code is
  MIT-attributed; the builder never writes `/system` or eMMC. Copy the modules
  and loader to `/data/n3/runtime_selinux` on N3ROOT with the modules labelled
  `u:object_r:system_file:s0`; the loader mounts SD-card ext4 read-only and
  loads the module from the card. `status|enable|disable` switch at runtime
  (under Enforcing run the loader from the `dji_services` context; adb `su`
  lacks module-load permission); a reboot (or removing the card files)
  restores the boot-time state. See [`docs/OVERLAY.md`](docs/OVERLAY.md).

The CLI is the primary interface. Output is human-readable by default and
machine-readable with `--json`.

## Custom-OS overlays

Local, user-supplied custom-OS trees can be validated and staged without
putting any payloads in this repository. Overlays are governed by a profile's
optional `custom_os` policy (allowed target roots, flat-vendor rules, labels,
modes, forbidden/preserved stock files) and a manifest with mandatory modes,
labels, sizes and SHA-256 hashes; `/system`, `/boot` and `/cache` are always
forbidden.

```sh
python3 -m odji_sd_builder.cli validate-overlay \
  --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir>
python3 -m odji_sd_builder.cli stage-overlay \
  --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --map /vendor=<vendor-tree-copy> --map /data=<data-tree-copy>
python3 -m odji_sd_builder.cli plan --profile n3-29024 --stock <stock-dir> \
  --out <out-dir> --overlay <overlay-dir>
python3 -m odji_sd_builder.cli build --profile n3-29024 --stock <stock-dir> \
  --out <out-dir> --overlay <overlay-dir> --zig <zig>
```

`bake-overlay-ext4` is an optional host-side helper that bakes a validated
overlay into a copy of an ext4 image with `debugfs` (never the source image or
a device). See [`docs/OVERLAY.md`](docs/OVERLAY.md) for the profile/manifest
schemas, the N3 and G3 baked-card plans, SD init handoff integration and safety
limits.

Both G3 profiles (`g3-35808` and `g3-38460`) declare a `custom_os` policy for
flat `/vendor` files (G3VENDOR) plus the `/data` tree, preserving stock
`build.prop` and `lib64/gps.default.so`. Generic custom-OS handoff is opt-in on
G3 and keeps the stock UI fallback:

```sh
python3 -m odji_sd_builder.cli plan --profile g3-38460 --stock <stock-dir> \
  --out <out-dir> --option custom_os_hook=1
python3 -m odji_sd_builder.cli build --profile g3-38460 --stock <stock-dir> \
  --out <out-dir> --root-uuid <uuid> --zig <zig> --option custom_os_hook=1
```

The hook build adds the generic `g3_custom_os` service to `sdsvc.x` (on
trigger `sd_os_handoff`), emits the clean-room Zig-built preload
`g3_custom_os.so` for `/vendor/g3_custom_os.so`, and expects the local handoff
script at `/data/g3/custom_os_handoff.sh`. Default G3 builds without the option
keep the stock-UI-only/TinkerGlass handoff unchanged.

## DVR control

The optional DVR helper controls the stock `NormalRecord` recorder (what the
goggles panel shows, including live video and OSD) and can pull the finished
clip over ADB. Build it with `tools/dvr/build.sh`, then use
`python3 -m odji_sd_builder.cli dvr record --serial <serial> --seconds N --pull <dir>`.
See [`docs/DVR.md`](docs/DVR.md) for the architecture, hook/Raven integration
and current N3/G3 compatibility notes.

## Platform support

The core and plugins are pure Python (plus host-side Zig cross-compilation of
the target payload). Linux is the currently validated build/device host. macOS
and Windows are intended to be first-class build hosts; platform-specific
device probing and SD-card writing are being isolated behind adapters. Android
(Termux) is best-effort/companion only, not a primary build host. See
[`docs/PLATFORM.md`](docs/PLATFORM.md).

## Attribution

Goggles 3 build pins and approach are based on
[earlynerd/second-sight](https://github.com/earlynerd/second-sight) (MIT).
See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for the full license and
thanks. ODJI reverse-engineering knowledge lives in
[LAP87/OpenDJI](https://github.com/LAP87/OpenDJI).

## Contributing

- Never commit DJI binaries, firmware images, decompiled code, keys, serials
  or device-specific secrets.
- Profiles contain metadata/hashes and declarative rules only.
- Keep the core goggle- and firmware-agnostic; add device behavior to plugins
  and per-build values to profiles.
- Preserve MIT notices and attribution when adapting third-party code.
