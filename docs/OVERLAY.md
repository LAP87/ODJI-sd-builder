# Custom-OS overlays and baked-card planning

`ODJI SD Builder` can validate and stage **local, user-supplied** custom-OS
overlays into copies of card directory trees or ext4 images. The core
(`odji_sd_builder/core/overlay.py`) is goggle- and firmware-agnostic: all
device-specific roots, labels, modes and handoff fields come from a profile's
optional `custom_os` block and from the local overlay manifest.

**Nothing from an overlay is shipped in this repository.** Overlay payloads,
firmware images, scripts and manifests stay on the owner's host (for example
in a git-ignored directory); only synthetic test fixtures live in `tests/`.
Keep third-party payloads (including AGPL-licensed custom OSes) outside this
MIT repository and preserve their own notices when distributing a locally
built card.

## Safety boundary

- Allowed write roots come from the profile (defaults: `/vendor` and `/data`).
- `/system`, `/boot`, `/cache`, `/dev`, `/proc` and `/sys` are always forbidden
  as overlay targets, regardless of profile data.
- Manifest source paths are relative to the overlay directory and are opened
  without following symlinks. Symlinks anywhere in a source path are rejected.
- Every file has mandatory `mode`, `label`, `size` and `sha256`; sources are
  hashed during validation and re-hashed while copying.
- Destination trees/images are copied or staged only after all hashes,
  conflicts and preserved-file checks pass. Existing destination symlinks are
  rejected.
- No device/USB/ADB access is performed by any command here. `bake-overlay-ext4`
  only operates on a copy of a host image file and refuses the same
  source/destination path.

## SELinux mode on the N3 SD OS

The N3 SD payload defaults to **Permissive** (`selinux: "permissive"` in the
profile) so modding workflows can use configfs, properties, `/dev/mem`,
ptrace, binders, DVR helpers and custom-OS handoff scripts without a per-domain
SELinux policy for every experiment. The eMMC controller remains disabled in
the DTB, `/system` stays untouched, and `/vendor` is still the card's
N3VENDOR partition, so Permissive does not expose stock partitions.

Build a stock-parity **Enforcing** payload explicitly when needed:

```sh
python3 -m odji_sd_builder.cli build --profile n3-29024 --stock <stock-dir> \
  --out <out-dir> --zig <zig> --option selinux=enforcing
```

The choice is bootargs-only (`androidboot.selinux` and `enforcing=1` for
Enforcing); the generated `sdsvc.x`/rootfs stay the same. The selected mode is
recorded in `manifest.json` (`selinux`) and printed by `plan`.

## Profile `custom_os` schema

Existing profiles without this block remain valid and use the generic default
policy (flat `/vendor` files with `vendor_file`, `/data` tree with
`system_data_file`/`shell_data_file`). A profile can narrow or extend the
policy with:

```json
"custom_os": {
  "schema_version": 1,
  "supported_kinds": ["flat-v1", "script"],
  "allowed_roots": ["/vendor", "/data"],
  "vendor": {
    "dir": "/vendor",
    "flat_only": true,
    "label": "u:object_r:vendor_file:s0",
    "allowed_modes": ["0644", "0755"],
    "forbidden_dests": ["/vendor/lib64/gps.default.so"],
    "preserve_files_sha256": {"lib64/gps.default.so": "<64-hex stock sha256>"}
  },
  "data": {
    "dir": "/data",
    "default_label": "u:object_r:system_data_file:s0",
    "shell_tmp_label": "u:object_r:shell_data_file:s0",
    "default_mode": "0771",
    "allowed_modes": ["0600", "0640", "0644", "0755", "0771"],
    "dir_modes": ["0700", "0750", "0755", "0770", "0771"],
    "shell_tmp_prefix": "/data/local/tmp"
  },
  "boot": {
    "handoff_trigger": "custom_os_handoff",
    "service": "custom_os_boot",
    "script": "/data/custom_os/handoff.sh",
    "carrier": "/system/bin/fake_ui",
    "preload": "/vendor/custom_os_preload.so",
    "gates": {
      "bootmode_path": "/sys/bootmode",
      "bootmode_normal": "0",
      "aging_state": "/data/dji/amt/state",
      "aging_modes": ["aging_test", "link"]
    }
  }
}
```

Field notes (fail-closed; unknown keys are rejected):

| Field | Meaning |
|---|---|
| `schema_version` | Must be `1`. |
| `supported_kinds` | Optional allowlist of manifest `kind` / `boot.kind` tokens. OS-specific tokens are profile data, not core code. |
| `allowed_roots` | Optional; if present must match the configured vendor and data dirs. Forbidden roots are rejected. |
| `vendor.dir`, `data.dir` | Absolute, normalized target roots (must be distinct, non-overlapping, not forbidden). |
| `vendor.flat_only` | Default `true`: only direct files under `vendor.dir` (one path component). |
| `allow_dirs` | Whether manifest directories are allowed under the root (`false` for flat vendor, `true` for data). |
| `label` / `allowed_labels` | Full `u:object_r:<type>:s0` context or short `<type>`; normalized to both. |
| `allowed_modes`, `dir_modes` | Octal strings; special bits (setuid/setgid/sticky) are rejected. |
| `forbidden_dests` | Absolute target paths that overlay files/dirs may not use. |
| `preserve_files_sha256` | Map of path relative to the root to expected stock SHA-256. These paths are implicitly forbidden targets and are verified in destination trees/images before/after staging. |
| `data.shell_tmp_prefix` | Path prefix (default `/data/local/tmp`) whose entries must use `shell_tmp_label` (default `shell_data_file`); set `null` to disable. |
| `boot` | Generic handoff hook fields consumed by plan/build integration: `handoff_trigger`, `service`, `script` and `preload` (below allowed roots), read-only `carrier` (may be `/system/...`), and free-form `gates`. |

The normalized profile fields are available to plugins through
`policy_from_profile(profile.data)` and `custom_os_plan_fields(profile.data,
validated_overlay)`. `plan` attaches `custom_os` fields (policy summary,
`boot` hook fields and optional `overlay` report) whenever the profile declares
`custom_os` or `--overlay` is supplied; `build` passes the overlay path through
`BuildOptions.options["overlay"]` / `["custom_os"]` and records the fields in
the manifest.

## Overlay manifest schema (`overlay.json`)

```json
{
  "schema_version": 1,
  "name": "example-local-overlay",
  "version": "0.1.0-local",
  "kind": "script",
  "provenance": {
    "source": "local checkout or build output",
    "license": "AGPL-3.0-or-later",
    "redistributable": false
  },
  "dirs": [
    {"target": "/data/example", "mode": "0771", "uid": 0, "gid": 0,
     "label": "system_data_file"}
  ],
  "files": [
    {
      "src": "files/vendor/example.so",
      "target": "/vendor/example.so",
      "mode": "0644",
      "uid": 0,
      "gid": 0,
      "label": "vendor_file",
      "size": 1234,
      "sha256": "<64-hex sha256>"
    }
  ],
  "boot": {
    "kind": "script",
    "script": "/vendor/example.sh",
    "state": {"disabled_marker": "/data/example/disabled"}
  }
}
```

Rules:

- `schema_version` must be `1`. Unknown top-level/entry fields are rejected.
- `name`, `version`, `kind`, `provenance`, `notes` and `boot` are optional
  metadata; `name`/`version` default to `custom-overlay`/`0`. If the profile
  sets `supported_kinds`, the manifest must declare a matching `kind` or
  `boot.kind` (they must agree if both are present).
- `files` is mandatory (aliases: `vendor_files` + `data_files`, with `dest` as
  an alias for `target`). `dirs` is optional (alias: `data_dirs`). Do not mix
  the alias forms.
- Every file entry requires `target`/`dest`, `mode`, `label`, `size`, `sha256`.
  `src` is required unless the source lives at
  `<overlay-root>/<target without leading slash>`, in which case it may be
  omitted. `mode` is a 3–4 digit octal string normalized to 4 digits; `uid`/
  `gid` default to `0`.
- `sha256` must be 64 hex characters, `size` must match the source bytes, and
  the declared `mode`/`label` must be allowed by the target root policy.
- Targets are normalized absolute paths below an allowed root, with safe
  `[A-Za-z0-9._+-]` components, no `.`/`..`, no trailing/repeated slashes and
  no control characters. Vendor targets are flat when `flat_only` is true.
- Entries under the data root's `shell_tmp_prefix` must use the shell label.
- Duplicate targets, file targets used as another target's parent, and
  forbidden/preserved stock paths are rejected.
- `boot` is free-form JSON metadata for plugins; string values beginning with
  `/` are checked as safe absolute paths (metadata such as a `/system/...`
  read-only carrier is allowed; it is not a write target).
- `overlay_digest` is a deterministic SHA-256 over the normalized, sorted
  manifest; `manifest_sha256` is the SHA-256 of the raw manifest file.

## CLI (host-only)

```sh
# Validate manifest schema, paths, labels, modes and every source hash.
python3 -m odji_sd_builder.cli validate-overlay \
  --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> [--json]
# Optionally apply a profile's custom_os policy:
python3 -m odji_sd_builder.cli validate-overlay \
  --profile n3-29024 --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir>

# Stage into host directory copies (copy only after hashes/conflicts pass).
python3 -m odji_sd_builder.cli stage-overlay \
  --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --map /vendor=<vendor-tree-copy> --map /data=<data-tree-copy> \
  [--overwrite] [--json]
# or --dest-root <tree> to map /vendor -> <tree>/vendor, /data -> <tree>/data

# Optional ext4 copy helper (uses debugfs/e2fsck; never modifies the source).
python3 -m odji_sd_builder.cli bake-overlay-ext4 \
  --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --source-image <image-copy-source> --dest-image <new-image-copy> \
  --map /vendor=/ --map /data=/.n3-android-29024/data \
  [--overwrite] [--json]
# Split-partition images (bake only one root per image copy):
python3 -m odji_sd_builder.cli bake-overlay-ext4 \
  --profile n3-29024 --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --source-image <n3vendor-copy.ext4> --dest-image <n3vendor-baked.ext4> \
  --only-root /vendor --map /vendor=/
python3 -m odji_sd_builder.cli bake-overlay-ext4 \
  --profile n3-29024 --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --source-image <n3root-copy.ext4> --dest-image <n3root-baked.ext4> \
  --only-root /data --map /data=/.n3-android-29024/data

# Plan/build integration hooks:
python3 -m odji_sd_builder.cli plan --profile n3-29024 --stock <stock-dir> \
  --out <out-dir> --overlay <overlay-dir>
python3 -m odji_sd_builder.cli build --profile n3-29024 --stock <stock-dir> \
  --out <out-dir> --overlay <overlay-dir>
```

`--profile` is optional; when given, the profile's `custom_os` policy is
validated and applied. Without it the generic default policy is used.
`stage-overlay` reports applied modes, requested ownership (applied when host
permissions allow `chown`), labels/contexts and preserved-file checks.
`apply_security_labels=True` (API only) may also try to set the host
`security.selinux` xattr; image baking applies labels with `debugfs`.

## N3 baked-card plan (generic pattern)

`n3-29024` (01.00.0900) declares a `custom_os` policy with flat `/vendor`
files, a `/data` tree, opt-in `custom_os.boot` hook defaults (`n3_custom_os`,
`/vendor/n3_custom_os.so`, `/data/n3/custom_os_handoff.sh`, trigger
`sd_os_handoff`), and hash-preserved stock vendor files (`build.prop`,
`default.prop`, and `lib64/gps.default.so`).

N3 card layout and invariants:

| Partition | Use | Custom-OS rule |
|---|---|---|
| `N3ROOT` (p2, ext4) | SD root clone under `/.n3-android-29024` (`system`, `vendor`, `data`, `cache`, ...), plus payload in `/.n3-boot` | Data-side overlay files/dirs target `/data/...` and are staged under the subtree's `data/` directory (`/.n3-android-29024/data`). Keep the generated `sdsvc.x`/payload copies consistent with the build. |
| `N3VENDOR` (p4, ext4, fixed label/UUID) | clean stock `/vendor` clone mounted read-only at `/vendor` | Only new flat `/vendor/<name>` files allowed (for example a profile prefix/namespace such as `tg_*` or `raven_*`). Never overwrite stock vendor files; preserved hashes (e.g. `lib64/gps.default.so`) are verified before and after baking. |
| `N3VIDEO` (p3, exFAT) | media/DVR | **Never** built, formatted, fscked, staged, or written by overlay code or card deploys. Preserve it across rebuilds. |
| `N3BOOT` (p1, vfat) | optional payload copy | Keep payload copies in sync; no overlay files target it. |

Baking steps (host-only):

1. Obtain the custom-OS files locally from your own build/checkout (user-supplied;
   never commit them). Generate `overlay.json` with exact modes, labels, sizes
   and SHA-256 values.
2. Validate it against the profile policy (`validate-overlay --profile ...`).
   Profile `vendor` policy is flat-only with `vendor_file` labels and stock
   preserved hashes; `data` policy allows `system_data_file` and
   `shell_data_file` (the latter required under the shell temp prefix).
3. Work on copies of the card trees or images. Stage vendor files into a copy
   of the vendor tree (or bake into a copy of `N3VENDOR.ext4` with
   `--map /vendor=/`) and data files into the N3ROOT subtree's `data`
   directory (or `--map /data=/.n3-android-29024/data`). Verify hashes, modes,
   ownership and SELinux labels (`u:object_r:vendor_file:s0` for flat vendor,
   `u:object_r:system_data_file:s0`/`shell_data_file:s0` for data), clean
   `e2fsck`, and the partition's label/UUID. Leave `N3VIDEO` untouched.
4. SD init handoff (owned by the n3-init integration): the generated `sdsvc.x`
   has a generic `on <handoff_trigger>` action from the profile `boot` block
   (`handoff_trigger`, `service`, `script`, `carrier`, `preload`, `gates`).
   The hook launches exactly **one** active custom OS per boot, gated by
   bootmode/aging/kill-switch checks, and always falls back to the stock UI
   (`dji.glasses_service`/stock service state) on skip, missing files or
   failure. Do not start two custom-OS triggers from one card; use one
   overlay/kind per card/profile or a single dispatcher that selects one.
5. Rebuild the boot payload and any `sdsvc.x` copies/initramfs/bootstrap hash
   pins when the handoff hook changes; keep `/.n3-boot` and `N3BOOT` copies
   synchronized.
6. Deploy only validated image copies for p1/p2/p4 to a backed-up/spare card
   and never write p3 `N3VIDEO`. Keep card kill switches (early-boot
   `.n3-boot/DISABLED`, overlay/profile disabled markers, card removal ->
   stock boot) and verify stock UI fallback and stock eMMC recovery.

Licensing: the MIT builder generates only generic hook/validation/planning
code. Proprietary/N3-vendor binaries and AGPL-licensed custom-OS payloads
(such as Tinkerglass or Raven builds) remain owner-supplied local inputs,
must not be committed to this repository, and keep their original notices in
any local bundle.

### N3 build options (`--option`)

- N3 bootargs are always generated clean: `initcall_debug`, the explicit
  `lsm=lockdown,yama,loadpin,safesetid,integrity,selinux` list and forwarded
  device identifiers (`chip_sn`, `board_sn`, `production_sn`, `wifi_key`) are
  omitted; `security=selinux` and `androidboot.selinux=permissive|enforcing`
  stay in place.
- `autoboot=1` emits `out/autoboot/` (`n3sd.so`, `n3sd_boot.rc`,
  `n3sd_autoboot.sh`, and `trigger/upgrade_info` +
  `trigger/UP_INFO_BLK_UP_TEST_SAVED_CMD`). On a stock boot the
  `/cache/upgrade_test` saved command loads `/vendor/n3sd_boot.rc` via
  `ctl.loadrc`, the service preloads `/vendor/n3sd.so` into the stock
  `dji_glasses` carrier in `dji_services`, and the script re-arms the trigger
  and performs the one-shot kexec after verifying the card and letting stock
  userspace settle. No `default.prop` or `/system` change is involved. This is
  an output artifact bundle; `build` never writes it to a device.
  Safety invariants:
  - Both `/cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD` **and**
    `/cache/upgrade_test/upgrade_info` are validated as empty or matching our
    exact payload/tag before planting or removing (foreign OTA tags are left
    untouched).
  - `n3_autoboot.c` scans up to 16 KiB / 256 env entries, returns cleanly for
    any process without `N3_SD_AUTOBOOT=1`, and requires
    `/vendor/n3sd_autoboot.sh` to be a non-symlink regular file (`O_NOFOLLOW` +
    `S_IFREG`) before exec.
  - Fallback/recovery modes (removed card, `.n3-boot/DISABLED`,
    `n3sd_autoboot.off`) and the freestanding `n3sd.so` build should be checked
    with `n3sd_autoboot.dryrun` before relying on permanent autoboot.
- `odji_menu=1` emits the stock-menu ODJI OS selector (host output, not written
  to a device):
  - `n3_odji_menu.so` → flat `/vendor/n3_odji_menu.so`; the generated
    `sdsvc.x` adds it as `LD_PRELOAD` (and `N3_ODJI_MENU=1`) only to the stock
    `service dji_glasses /system/bin/dji_glasses -g -f`. The preload gates on
    that env marker, euid 0, the `dji_glasses` process and build `29024`
    (`ro.build.version.incremental`), then adds a single `ODJI` row to the
    stock main sidebar (`DuThemedControlsMainMenu`, using the N3 0900 GOT
    object-vtable slot) via `MxBindableAbstractMenu_AddItemFromData` after a
    zero-count stock Reload. Selecting that row swaps the list to the ODJI OS
    page: `Back`, `Stock`, and one row per `/data/n3/os.d/<id>.sh` entry;
    the Back row returns to the main list. Selecting an entry atomically
    writes `/data/n3/custom_os.selection`; a custom entry reboots, while
    Stock returns to the main page. Rows use fresh `EwNewStringAnsi` strings
    and cleared enable outlets; a missing symbol, unsupported build or failed
    page permission leaves the stock UI untouched. `/data/n3/odji_menu.off`
    disables it for a session.
    The same preload also interposes the N3 PWM buzzer entry points
    (`buzzer_play`/`stop`, `gs_buzzer_*`): touching `/data/n3/beeps.off`
    mutes every PWM tone immediately (checked per call, no restart); without
    the file calls are forwarded to the stock implementation unchanged.
  - `odji_menu/custom_os_handoff.sh` → `/data/n3/custom_os_handoff.sh`: generic
    boot dispatcher. Entries are regular non-symlink scripts under
    `/data/n3/os.d/<id>.sh` (`id` is `[A-Za-z0-9._-]+`, max 40 chars, not
    starting with `.` or `..`, not `stock`/`none`; optional first line
    `# name: Display Name`). At boot it reads the selection (trimmed first
    line; `stock`, `none` or empty stays stock), runs
    `/system/bin/sh /data/n3/os.d/<id>.sh start`, and restores the stock UI on
    a non-zero exit. `/data/n3/DISABLED` and charger bootmode skip it.
  - `odji_menu/odji_select.sh` → `/data/n3/odji_select.sh`: helper for custom
    OSes or hosts: `odji_select.sh <stock|id> [reboot]` writes the selection
    atomically and optionally reboots. A custom OS's own "return to stock" hook
    only needs this selection change plus a reboot; it always lands back in
    the stock SD-card OS.
  - The selector is only part of the stock SD-OS UI. Tinkerglass, Raven or any
    other custom OS runs its own UI/process and does not load
    `n3_odji_menu.so`; do not embed the ODJI menu in them. `odji_menu=1`
    auto-enables the profile `custom_os.boot` hook (service `n3_custom_os`)
    unless a conflicting `custom_os_hook`/`custom_os`/`overlay` option disables
    it, in which case the build fails closed. The generated handoff/select
    scripts are local baking inputs; keep owner-supplied entry scripts and
    custom-OS payloads outside this MIT repository.
  - A local entry is a tiny owner-supplied script on the card, for example an
    existing Tinkerglass/Raven install gets `/data/n3/os.d/tinkerglass.sh` and
    `/data/n3/os.d/raven.sh` wrappers whose ids match the previous selection
    names and whose bodies call that OS's own start command; the optional
    `# name:` line sets the menu label. Up to 8 entries are listed. The menu
    rescans `/data/n3/os.d` and the selection when the ODJI page opens.
  - Host tests cover the preload injection/parser and the handoff/select
    scripts. Live N3 0900 validation (2026-12-21) covered menu load, Stock/Back
    selection, custom-entry selection and boot (Tinkerglass) and returning to
    the stock SD OS with `odji_select.sh stock reboot`; the earlier data-source
    wrapper and EW-reclaim crashes were fixed by fresh EW strings, deferred
    page switching via `EwPostSignal`, cleared enable outlets, EW-safe action
    slot markers, and fsync of the selection rename.

- `runtime_selinux=1` emits an opt-in, host-only N3 runtime SELinux helper
  (`runtime_selinux/`):
  - `n3_selinux_permissive.ko` / `n3_selinux_enforcing.ko` → freestanding
    kernel modules built with Zig against the stock module vermagic from the
    user-supplied stock tree; each writes `0` or `1` to
    `/sys/fs/selinux/enforce` and returns `-ECANCELED` so it does not stay
    loaded. `n3_selinux_dmslice` is the static AArch64 dm-linear helper, and
    `n3_selinux.img` is the reviewed upstream 4 MiB ext4 image labelled
    `n3_selinux` with both modules labelled `system_file` (image UUID and
    timestamps are deterministic for a given root UUID/build).
  - The option is based on the reviewed and merged OpenDJI PR #92
    (`LAP87/OpenDJI`, MIT, Copyright (c) 2026 LAP87); attribution is in
    `plugins/n3/NOTICE.md` and `THIRD_PARTY_NOTICES.md`. It is off by default
    and is host-only: the builder performs no device writes, and the generated
    card-first `n3_selinux_load.sh` (`status|enable|disable`) checks the
    already-mounted `/data/n3/runtime_selinux` tree and otherwise scans card
    N3ROOT ext4 partitions by UUID (`mmcblk0` in the SD OS, `mmcblk1` on a
    stock eMMC boot), mounts the card read-only with `noload,nodev,nosuid`, and
    loads the `system_file`-labelled module. It never writes `/system` or eMMC
    and does not create the upstream tool's temporary unauthenticated TCP
    shell.
  - Card deployment (manual/host-side, never done by the builder): copy both
    `.ko` files and `n3_selinux_load.sh` to
    `/.n3-android-29024/data/n3/runtime_selinux/` on N3ROOT (visible as
    `/data/n3/runtime_selinux` in the SD OS), mode `0644` for the modules and
    `0755` for the loader, owner `root:root`. The two `.ko` files must carry
    `security.selinux=u:object_r:system_file:s0` on the card ext4 (for example
    via `debugfs ea_set` on an image copy or `chcon` on a permissive SD OS
    boot; the loader script keeps the normal `/data` label such as
    `u:object_r:system_data_file:s0`). The loader finds the files in the
    already-mounted `/data` tree or by mounting N3ROOT read-only from the
    card, then `insmod`s the module as root/`dji_services`. Under
    Enforcing, invoke the loader from the `dji_services` context (the same
    root path upstream PR #92 uses); a root adb `su` shell lacks
    `system:module_load` permission. SELinux mode is RAM-only: `disable`
    switches back, a reboot restores the boot-time mode, and removing the
    directory from the card removes the helper. Nothing is installed in
    `/vendor` or the inactive vendor slot.
  - The upstream `n3_selinux.img` and `n3_selinux_dmslice` artifacts are
    emitted for compatibility/research (for an owner-supplied spare slice or
    card image); this builder never writes them to eMMC.
  - Host tests cover option parsing, plan reporting, template
    safety/attribution, deterministic labelled image creation, and the loader
    against mock device commands, plus an opt-in full build integration test
    when `ODJI_N3_STOCK_DIR`/`ODJI_ZIG` are set.
  - Live-verified on 2026-12-22 on N3 fw 01.00.0900 (build 29024) SD OS
    (`N3SDADB`, permissive boot): both modules labelled
    `u:object_r:system_file:s0` and the loader were deployed to
    `/data/n3/runtime_selinux` on N3ROOT and driven from the `dji_services`
    context. `disable` switched to Enforcing (adb `su` could no longer read
    `enforce`; the module was absent from `/proc/modules`), `enable` under
    Enforcing loaded the card-labelled permissive module and returned to
    Permissive, and a control copy labelled `system_data_file` failed
    `insmod` under Enforcing while the mode stayed Enforcing. The loader was
    also live-verified on a stock eMMC boot (Enforcing) with `/data` on eMMC
    and no helper files there: it fell back to mounting card N3ROOT read-only
    by UUID and switched both modes (Enforcing→Permissive→Enforcing→Permissive).
    Stock boot was held with the card `.n3-boot/DISABLED` marker and the SD-OS
    autoboot trigger returned to the SD OS after removing it.

### N3 early-init and slot-fallback notes

- Early-init `devtmpfs` exposes `/dev/<part>` rather than `/dev/block/<part>`
  symlinks before `ueventd` starts; `ODJI-sd-builder` resolves both forms via
  `partition_device.sh`. Hardcoding `/dev/block/mmcblk1p2` in early-init hooks
  causes repeated boot failures.
- Repeated failed boots increment the LK `crash_counter` and trigger A/B slot
  fallback. Because `/cache` (`upgrade_info`) and `env` (`dji.build.version`)
  are shared across slots and only updated by an OTA (never by slot fallback),
  the About screen can display a stale firmware version (for example
  `01.00.09.00`) while the active slot is actually running a different build
  (for example `01.00.1000`). Confirm the running slot using
  `/vendor/default.prop` (`ro.dji.build.version`) or the DUML system build date
  (`0x3c 00/FF`), not the About screen alone.
- N3 has no button-combo Android recovery UI and stock `/system/etc/upgrade.json`
  sets `enable_storage_upgrading=disable`. When antirollback allows, use
  official **DJI Assistant 2 (Consumer Drones Series)** Refresh/Downgrade to
  restore a clean stock slot instead of editing eMMC partitions directly.

## G3 baked-card plan and optional generic hook

Both `g3-38460` (01.00.1600) and `g3-35808` (01.00.1500) profiles declare a
`custom_os` policy with flat `/vendor` files, a `/data` tree and preserved
stock vendor files (`build.prop` per build and `lib64/gps.default.so`):

| Partition | Use | Custom-OS rule |
|---|---|---|
| G3ROOT (p2, ext4) | SD root clone under `/.g3-android-<build>` (`system`, `vendor`, `data`, `cache`, ...) | Data-side overlay files/dirs target `/data/...` and are staged/baked under `/.g3-android-38460/data` (or `/.g3-android-35808/data`). Keep the generated `sdsvc.x`/payload copies in sync. |
| G3VENDOR (p4, ext4, fixed UUID) | clean stock `/vendor` clone mounted read-only at `/vendor` | Only new flat `/vendor/<name>` files allowed (for example `g3_*` or a profile prefix). Never overwrite stock vendor files; `build.prop` and `lib64/gps.default.so` hashes are preserved and verified before/after baking. |
| G3VIDEO (p3, exFAT) | media/DVR | **Never** built, formatted, fscked, staged, or written by overlay code or card deploys. Preserve it across rebuilds. |
| NATARTOS (p1, vfat/fat32) | optional launcher/recovery | No overlay files target it. |

Example host-only baking commands for G3:

```sh
python3 -m odji_sd_builder.cli validate-overlay \
  --profile g3-38460 --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir>
python3 -m odji_sd_builder.cli stage-overlay \
  --profile g3-38460 --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --map /vendor=<g3vendor-tree-copy> --map /data=<g3root-tree-copy>/.g3-android-38460/data
python3 -m odji_sd_builder.cli bake-overlay-ext4 \
  --profile g3-38460 --manifest <overlay-dir>/overlay.json --overlay-root <overlay-dir> \
  --source-image <image-copy-source> --dest-image <new-image-copy> \
  --map /vendor=/ --map /data=/.g3-android-38460/data
```

The G3 generic custom-OS handoff hook is opt-in so default builds keep the
existing stock-UI/TinkerGlass handoff path unchanged. Enable it with
`--option custom_os_hook=1`, `--option custom_os=<overlay>` or `--overlay
<dir>` (and disable explicitly with `--option custom_os_hook=0`). The profile
`custom_os.boot` block supplies defaults (service `g3_custom_os`, carrier
`/system/bin/dji_glasses`, preload `/vendor/g3_custom_os.so`, script
`/data/g3/custom_os_handoff.sh`, trigger `sd_os_handoff`).

A hook-enabled G3 build:

- adds `service g3_custom_os /system/bin/dji_glasses` with `LD_PRELOAD` and the
  `G3_CUSTOM_OS`/`G3_CUSTOM_OS_SCRIPT` environment to generated `sdsvc.x` (and
  the initramfs `g3-dvr-init.rc` copy);
- arms the stock UI synchronously (`setprop dji.glasses_service 1`) before
  `trigger sd_os_handoff`; the handoff trigger records
  `sys.g3_sd_os.handoff_ready=1` and starts the hook service;
- compiles the clean-room AArch64 preload template with Zig as
  `g3_custom_os.so` (mode 0644) in the bundle, records `custom_os_hook` and
  overlay `custom_os` fields in `manifest.json`, and expects the preload/handoff
  script to be supplied locally via the overlay (flat `/vendor/g3_custom_os.so`
  plus `/data/g3/custom_os_handoff.sh`);
- fails closed on invalid hook fields, vendor-specific hook names, conflicting
  options, invalid overlay manifests or missing pinned stock files. The preload
  only execs the handoff script when the marker/env/file checks pass; otherwise
  it exits silently and the already-armed stock UI remains.

## G2 baked-card plan and companion options

`g2-19109` (`e3t_zv900`, fw `01.12.0000` / module build `10.00.81.84`, Linux
`4.9.130-rt125-gcc9451ce`) remains **`status: "partial"`** and refuses full
SD-OS kernel `Image`/rootfs builds until early pre-`free_initmem()` `.init`
capture and Linux 4.9 cold-state kernel patching are derived on hardware.
Goggles 2 has **no recovery partition**: never write stock eMMC partitions,
`env`, `boot0`/`boot1`, or internal media during development.

| Partition | Use | Custom-OS rule |
|---|---|---|
| `G2ROOT` (p2, ext4) | SD root clone under `/.g2-android-19109` (`system`, `vendor`, `data`, `cache`, ...), plus payload in `/.g2-boot` | `/data` overlay targets stage under `/.g2-android-19109/data` (`system_data_file`, `shell_data_file` under `/data/local/tmp`). |
| `G2VENDOR` (p4, ext4, fixed UUID) | clean stock `/vendor` clone mounted read-only at `/vendor` | Flat `/vendor/<name>` files only (`vendor_file`). Stock `build.prop`, `default.prop`, and `lib64/libpwirispq.so` are hash-preserved (G2 does not ship `gps.default.so`). |
| `G2VIDEO` (p3, exFAT) | media/DVR | Mapped to both `sdcard0`/`SD_Card` (visible) and `emulated`/`InternalStorage` (hidden alias `/dev/block/by-name/media`) so neither touches internal eMMC. Never written by overlay tooling. |
| `G2BOOT` (p1, vfat) | optional host-visible backup/recovery | No overlay files target it. |

Companion host-side options supported by `G2Plugin.plan()` and
`G2Plugin.build_companion()` (no device writes):

- **FDT transform & clean bootargs:** disables `dwmmc0@f9300000`, keeps both
  external SD (`dwsd0@f9304000`) and Wi-Fi SDIO (`dwsdio@f9308000`) `okay`,
  and omits `initcall_debug`, `lsm=`, and device identifiers (`chip_sn`,
  `board_sn`, `production_sn`, `wifi_key`).
- **`custom_os_hook=1`:** compiles freestanding `g2_custom_os.so`
  (`G2_CUSTOM_OS=1`, `G2_CUSTOM_OS_SCRIPT`, `MAX_ENV=256`, `MAX_ENVIRON=16384`,
  clean constructor return when unmarked, `O_NOFOLLOW` + `fstat` regular-file
  check).
- **`odji_menu=1`:** compiles freestanding `g2_odji_menu.so` targeting G2
  `19109` `libew_gls.so` (`GOT_MAIN=0x4283108`, `GOT_MORE=0x4285388`,
  `DS_OFFSET=72*8`, `SLOT_RELOAD=52`, `SLOT_DISMISS=54`, `SLOT_POST=57`) plus
  `g2_custom_os_handoff.sh` and `g2_odji_select.sh` for `/data/g2/os.d/<id>.sh`
  and `/data/g2/custom_os.selection`. G2 menus use `CoreOutline` (`+0xaa0`)
  rather than `CoreVerticalList`, so `g2_odji_menu.so` resolves
  `EwNewStringAnsi` from `libewrte_gfx_soft.11.00.so` when needed, does not
  call `CoreVerticalList_OnSetNoOfItems`, and relies on
  `MxBindableAbstractMenu_Reload` tail-calling `Postreload`.
- **`autoboot=1`:** emits `autoboot/g2sd.so`, `autoboot/g2sd_boot.rc`,
  `autoboot/g2sd_autoboot.sh` (stops/restores G2's 6 stock services from
  `start_dji_system.sh`, unmounts external `sdcard0` only, uses normal kexec
  window `0x5000000..0x1dffffff` below crashkernel `0x1f400000`), and
  `/cache/upgrade_test` trigger files with foreign-trigger protection on both
  `UP_INFO_BLK_UP_TEST_SAVED_CMD` and `upgrade_info`.

## Optional host-side image helper

`bake_overlay_into_ext4_copy(validated, source_image, dest_image,
target_prefixes=..., only_roots=...)` (and the `bake-overlay-ext4` CLI with
optional `--only-root`) copies the source
image to a temporary file next to `dest_image`, stages the overlay, replays
`mkdir`/`write`/`sif`/`ea_set` commands with `debugfs`, verifies readback
(hashes, owner/mode, `security.selinux`), re-checks preserved stock files,
runs `e2fsck -fn`, confirms the source image hash is unchanged, and only then
moves the verified copy to `dest_image`. It never writes to a device and
refuses `source_image == dest_image`. This is a convenience wrapper around
standard e2fsprogs host tools (the same mechanism used by local image
assembly scripts); keep any produced images local and out of git.

## Tests and limitations

- `tests/test_overlay.py` covers schema/policy rejection matrices, symlink
  escape, duplicate/conflicting targets, shell-temp labels, preserved hashes,
  staging conflicts, CLI validation/staging, clean-room checks and (when
  e2fsprogs is present) ext4 copy baking with a synthetic temp image.
- Host mode/ownership is preserved where the host permits `chown` (normally
  root); otherwise modes and recorded metadata/labels remain available for
  image tooling. SELinux labels are always validated and reported; applying
  them to a directory tree depends on host SELinux permissions, while the
  ext4 helper sets them via `debugfs` xattrs.
- Changing an overlay requires re-validating and rebuilding the affected
  card tree/image; there is no runtime install path in this design.
