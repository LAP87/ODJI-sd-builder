# G3 plugin integration notes

The existing `odji_sd_builder/core/plugin_api.py` contract is sufficient; no
core extension is needed. The plugin exposes:

- `PLUGIN` metadata (name `g3`, API version 1, device `e3t_zv902`)
- `validate_stock(profile, stock_dir)` — maps the core `Profile` from
  `profiles/g3-35808.json` / `profiles/g3-38460.json` to plugin pins and
  fail-closed verifies all locally supplied stock artifacts
- `build(profile, opts)` — returns `BuildResult` with `Image`,
  `retail-ram.dtb`, `rootfs.cpio.gz`, generated configs and `manifest.json`
- `G3Plugin` / `plugin` — object form of the same two methods
- `profile_from_core`, `profile_for_build`, `profile_for_release`,
  `detect_kernel_profile` — wrappers over the declarative profile pins

`BuildOptions.options` recognized keys (all optional except `root_uuid`):

| Key | Meaning |
|---|---|
| `root_uuid` | Required UUID of the user's `G3ROOT` ext4 partition |
| `init_capture` | Path to the 576 KiB `kernel_init.bin` (default `<stock_dir>/kernel_init.bin`) |
| `attempt`, `fixture_id` | 32-hex ids; random if omitted |
| `zig` | Path to Zig 0.15.2+ (default `$ZIG` or `PATH`) |
| `alpine_initramfs` | Local Alpine AArch64 initramfs-virt (downloaded to `cache_dir` if omitted) |
| `cache_dir` | Cache directory for the Alpine initramfs (default `<work_dir>/cache`) |
| `splash` | `default`, `stock`, or custom image path |
| `card_rc_sha256` | Optional expected on-card `sdsvc.x` hash override |
| `custom_os_hook` | `1`/`0` to enable/disable the optional generic custom-OS handoff service |
| `overlay`, `overlay_root` | Optional local overlay directory/manifest path (validated with the profile `custom_os` policy and enables the hook) |

The stock directory layout matches the read-only extraction output of the
upstream tool (`kernel_dump_full.img`, `kernel_init.bin`, `stock_live.dtb`,
`logo`, `iris_firmware/`, `stock_root/`, `system_init/`, `stock_configs/`,
`modules.sha256`, optional `extract_manifest.json`).

Device-facing modules (`extract.py`, `capture_init.py`, `provision.py`,
`autoboot.py`, `launcher.py`, `adb_watch.py`, standalone `cli.py`) are ported
for completeness but are never invoked by `validate_stock` or `build`; the
generic builder only performs host-side artifact validation and payload build.

Full payload builds additionally require `Zig 0.15.2+` on `--zig`/`$ZIG`/`PATH`
and `pyelftools` for ELF/relocation verification (imported lazily so plugin
import, metadata, profile selection and stock validation work without it).
