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
  - `g2` — Goggles 2, partial scaffold from our own observations; stock
    validation works, build refuses until the production kernel/FDT pins are
    derived on hardware.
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
| `g2-19109` | Goggles 2 (`e3t_zv900`) | `01.12.0000` | `19109` | Partial scaffold; stock validation only, build refused |

See [`profiles/README.md`](profiles/README.md) for the schema and contribution
rules.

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

The CLI is the primary interface. Output is human-readable by default and
machine-readable with `--json`.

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
