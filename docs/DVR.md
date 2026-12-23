# DVR control (solution)

`ODJI SD Builder` can control the goggles' stock DVR over ADB and record what
the panel shows (live video plus UI/OSD) to the SD card. The underlying finding
is documented separately in
[`LAP87/OpenDJI`](https://github.com/LAP87/OpenDJI/blob/docs/n3-dvr-control/findings/mods-and-ui/n3-dvr-control.md);
this document describes our implementation, usage and limitations.

## Components

| Piece | Purpose |
|---|---|
| `odji_sd_builder/dvr.py` + `odji-sd-builder dvr` | Host CLI: builds the argument list, pushes the helper, runs it over ADB and optionally pulls the finished clip. |
| `tools/dvr/odji-dvrctl.c` | On-device AArch64 helper: opens the stock recorder service via `libMediaRecorderClient.so` and exposes `status`, `info`, `start`, `stop`, `record --seconds N`, `fps`. |
| `tools/dvr/odji-dvr-hook.c` | Optional `LD_PRELOAD` hook for `dji_glasses`: uses the existing `RecordManager` singleton, watches `/data/dji/odji_dvr.cmd`, and writes `/data/dji/odji_dvr.status`. Does not displace the stock UI's media-server listener. |
| `tools/dvr/build.sh` | Cross-compiles both on-device pieces with Android NDK (aarch64, API 28). |
| `tools/dvr/tests/run_host_test.sh` | Host mock tests for both C tools (no device). |

No DJI binary or firmware is included. The helper dlopens the stock
`libMediaRecorderClient.so` already present on the goggles.

## Build

```sh
# NDK clang:
ANDROID_NDK_HOME=/path/to/android-ndk-r27c sh tools/dvr/build.sh
# or set CC=/path/to/aarch64-linux-android28-clang
```

Outputs (ignored by git): `tools/dvr/build/odji-dvrctl` and
`tools/dvr/build/odji-dvr-hook.so`.

## Host CLI

The CLI requires an explicit `--serial` so it never picks the wrong DJI device.
The helper is pushed to `/data/local/tmp/odji-dvrctl` and run on the device.
Use `--remote-helper PATH` or `$ODJI_DVR_REMOTE_HELPER` to override the
on-device path; on G2 stock root ADB use a `system_data_file` path such as
`/data/local/odji-dvrctl` or `/data/dji/odji-dvrctl`, because `/data/local/tmp`
is `shell_data_file` and is denied to `su`.

```sh
# read-only state
python3 -m odji_sd_builder.cli dvr status --serial N3SDADB
python3 -m odji_sd_builder.cli dvr info --serial N3SDADB --json

# record 5 seconds and pull the finished file to the host
python3 -m odji_sd_builder.cli dvr record --serial N3SDADB \
  --seconds 5 --pull ./clips

# start/stop separately (standalone helper caveat below)
python3 -m odji_sd_builder.cli dvr start --serial N3SDADB --fps 60000/1001
python3 -m odji_sd_builder.cli dvr stop --serial N3SDADB --pull ./clips
python3 -m odji_sd_builder.cli dvr fps --serial N3SDADB 50/1
```

`--helper PATH` or `$ODJI_DVRCTL` selects a different built helper. `--json`
returns the helper output, parsed status/path and pull result.

On the N3 SD-OS permissive debug payload, root ADB can run the helper directly
from `/data/local/tmp`; that is the currently live-validated path. The helper's
`NormalRecord` (id 0, the default) writes to
`/mnt/media_rw/sdcard0/DCIM/100MEDIA/DJI_*.MOV` on the SD card and pulls back
through the existing `/mnt/media_rw/sdcard0 -> emulated` alias. Never use
`--id 1` (`BackgroundRecord` targets internal eMMC storage).

## Important caveats

- **Listener replacement:** a standalone helper registers as the `client_gui`
  media-server listener, the same name stock `RecordManager` in `dji_glasses`
  uses. While it runs, and after it exits, the stock UI stops receiving recorder
  callbacks until `dji_glasses` is restarted (`setprop dji.glasses_service 0`,
  then `1`). For long-lived/UI integration use the hook below; for one-shot
  `record` commands a `dji_glasses` restart afterwards restores UI callbacks.
- **Enforcing / service domain:** stock and Enforcing systems restrict binder
  access to `u:r:dji_services:s0`. Run `odji-dvrctl` from `dji_services` (for
  example as a flat `/vendor` file through the existing service lane) or use
  the hook inside `dji_glasses`. Root ADB (`su:s0`) works on the permissive SD
  debug build, not on Enforcing stock.
- **G2 access/domain boundary:** G2 has no `dji_services` domain; its
  `dji_glasses` and `dji_media_server` services run in `dji_domain`. Stock root
  ADB (`u:r:su:s0`) lacks `default_android_service`/binder call permission to
  `RecorderService` (expected `-1004`) and cannot access `/data/local/tmp`;
  push/run the helper via a `system_data_file` path such as
  `/data/local/odji-dvrctl` (`--remote-helper`). The hook must run inside
  `dji_glasses`, and its `.so` needs `/vendor` + `vendor_file` under Enforcing
  (stock `/vendor` is read-only and the G2 full SD-OS build is currently
  partial/refused) or a permissive G2 SD OS. The current `g2_custom_os.so` is
  only a handoff carrier, not a persistent DVR hook loader. `/data/dji/*` is
  `system_data_file` and accessible to root/`dji_glasses`.
- **Thumbnail encoder dependency:** stock `NormalRecord` requests a JPEG
  thumbnail and deletes the finished clip as incomplete if `/dev/hx280` is
  missing. On N3 SD-OS this exposed a module-order bug: `vc_encoder.ko` must
  load after `codec_pm.ko` (and `codec_*`), matching stock `product_config.sh`.
  `profiles/n3-29024.json` now uses that order; the fixed payload rootfs was
  staged to the test card.
- **Video only:** stock `recorder_cfg.json` has `IsVideoOnly: true`; clips are
  H.264 video without audio, captured from the LCDC writeback pipeline (the
  actual panel composition including OSD).
- **G3:** the same stock recorder API/RecordManager symbols are present on
  G3; see the compatibility note in the finding and below. Live validation of
  this tool has been done on N3 only so far.

## Hook integration (Raven / Tinkerglass / stock UI)

For a UI/mod that owns `dji_glasses` (for example Raven's hidden stock UI or a
Tinkerglass analog mod), preload `odji-dvr-hook.so` into `dji_glasses` and
pre-create the command/status files:

```sh
# as root ADB:
: > /data/dji/odji_dvr.cmd
: > /data/dji/odji_dvr.status
chmod 0666 /data/dji/odji_dvr.cmd /data/dji/odji_dvr.status
# start dji_glasses with LD_PRELOAD including the hook, e.g.:
#   /vendor/odji-dvr-hook.so (flat vendor_file, 0644 mode is fine for dlopen)
```

Then write one command per line to `/data/dji/odji_dvr.cmd`:
`start`, `stop`, `toggle`, `status`, `fps 60000/1001`, or `fps`. The hook
truncates the file after reading it, logs to logcat tag `ODJIDVR`, and writes
the latest state to `/data/dji/odji_dvr.status` (`cmd=`, `init=`, `state=`,
`id=`, `fps=`, `path=`). Environment overrides: `ODJI_DVR_CMD`,
`ODJI_DVR_STATUS`, `ODJI_DVR_KEY_FLAG`, `ODJI_DVR_OFF_FILE`,
`ODJI_DVR_DISABLE`. The optional key flag lets a short Rec&Cap press toggle
NormalRecord; a kill-switch file (`/data/dji/odji_dvr.off`) disables it.

## Current compatibility status

- **N3 (`e3t_zv300`, fw 01.00.0900/build 29024):** live-verified on permissive
  SD OS: stock DVR trigger, valid H.264 1920x1080 30 fps clip recorded from
  Neo 2 live video + OSD, host CLI pull verified; hook host mock tests pass.
- **G3 (`e3t_zv902`, 1600/38460):** same stock `RecorderService` /
  `libMediaRecorderClient.so` exported API and the same `RecordManager`
  symbols/offsets; `/dev/hx280` and `test_record_client` exist. A quick stock
  Enforcing test confirmed the helper binary loads and runs on G3, but root
  ADB (`su:s0`) is denied the binder service (`RecorderService unavailable
  (ret -1004)`), exactly the domain boundary described above; run it in
  `dji_services` or via the hook for a real G3 recording test. Treat G3 as a
  compatible candidate until that live recording is verified.
- **G2 (`e3t_zv900`, fw `01.12.0000` / build `19109`):** stock
  `libMediaRecorderClient.so` exports the same C API, but `media_rec_param` is
  **336 bytes** (`venc_type` at `+0x4c`, `path` at `+0x50`, instead of N3/G3's
  600-byte `+0x50`/`+0x54`). `RecordManager` in `libapp_util.so` keeps the same
  `handle=+0x18` and `id=+0x2c` offsets, while lacking the
  `getGogglesRecordID`/`setGogglesRecordID` exports; the hook reads the raw
  `rm+0x2c` id and **refuses to start** if it is non-zero, so it never
  silently selects `BackgroundRecord` id 1 (eMMC). Both `odji-dvrctl` and
  `odji-dvr-hook` auto-detect `ro.product.device=e3t_zv900` (overridable with
  `ODJI_DVR_ABI=g2|n3|g3`). G2 19109 `libapp_util.so` exports both
  `_ZN11GlassCoolie27handleRecordCaptureKeyEventEbh` (the symbol the hook
  interposes) and the inner `_ZN11GlassCoolie17handleRecordEventEh`; the
  existing key-override symbol/ABI matches G2 statically (live physical-key
  validation still pending). `NormalRecord` id 0 uses the current microSD
  storage (`/mnt/media_rw/sdcard0`, DCF `/DCIM/100MEDIA/DJI_*`; live clip to
  confirm extension/container), while id 1 `BackgroundRecord` hardcodes
  `/mnt/media_rw/emulated` (eMMC). Host mock tests cover both ABIs, the G2
  no-get/set raw-id refusal and G2 key toggle; live G2 recording validation is
  pending (G2 SD OS remains partial and stock root ADB is denied
  `RecorderService` by SELinux).
