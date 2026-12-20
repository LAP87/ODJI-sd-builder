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
  - `g2` — Goggles 2, planned; to be implemented from our own observations.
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
| `g2-*` | Goggles 2 | — | — | Planned; profile/plugin to be derived from own hardware |

See [`profiles/README.md`](profiles/README.md) for the schema and contribution
rules.

## Quick start (scaffold)

```sh
python3 -m odji_sd_builder.cli list-profiles
python3 -m odji_sd_builder.cli show-profile n3-29024
python3 -m odji_sd_builder.cli validate-profile profiles/g3-35808.json
```

The generic build engine and plugin ports are being brought over from the
proven N3/G3 prototypes. Until they land, this repository provides the shared
profile format, plugin boundaries, attribution and validation CLI.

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
